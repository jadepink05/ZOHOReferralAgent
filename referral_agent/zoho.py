import logging
import time

import requests

from .logic import esc_coql, esc_criteria
from .logic import norm_text as logic_norm_text


log = logging.getLogger("referral_agent")


class ZohoError(RuntimeError):
    pass


class Zoho:
    """Thin Zoho CRM client. Reads Contacts, Deals and Users. Writes only to
    the Referrals and Referring Partners modules. Never creates Contacts,
    Accounts, Leads or Deals."""

    def __init__(self, cfg, http=None):
        self.cfg = cfg
        self.http = http or requests.Session()
        self._token = None
        self._token_exp = 0.0
        self._users = None
        self._user_names = None

    # ---- auth and plumbing -------------------------------------------------
    def _access_token(self):
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        r = self.http.post(
            f"{self.cfg.zoho_accounts_domain}/oauth/v2/token",
            data={
                "refresh_token": self.cfg.zoho_refresh_token,
                "client_id": self.cfg.zoho_client_id,
                "client_secret": self.cfg.zoho_client_secret,
                "grant_type": "refresh_token",
            },
            timeout=30,
        )
        data = r.json()
        if "access_token" not in data:
            raise ZohoError(f"Zoho token error: {data}")
        self._token = data["access_token"]
        self._token_exp = time.time() + int(data.get("expires_in", 3600))
        return self._token

    def _request(self, method, path, **kwargs):
        url = f"{self.cfg.zoho_api_domain}/crm/{self.cfg.zoho_api_version}/{path}"
        for attempt in (1, 2):
            headers = {"Authorization": f"Zoho-oauthtoken {self._access_token()}"}
            r = self.http.request(method, url, headers=headers, timeout=30, **kwargs)
            if r.status_code == 401 and attempt == 1:
                self._token = None  # expired: fetch a new one and retry once
                continue
            break
        if r.status_code == 204:  # Zoho returns 204 with no body when nothing matches
            return {}
        if not r.ok:
            raise ZohoError(f"{method} {path} -> {r.status_code}: {r.text[:500]}")
        return r.json()

    def coql(self, query):
        return self._request("POST", "coql", json={"select_query": query}).get("data", [])

    # ---- reads -------------------------------------------------------------
    def find_contact_by_email(self, email):
        """Exact match on primary or secondary email. Returns the Contact only
        when exactly one matches."""
        e = esc_criteria(email)
        out = self._request(
            "GET", "Contacts/search",
            params={"criteria": f"((Email:equals:{e})or(Secondary_Email:equals:{e}))"},
        )
        records = out.get("data", [])
        return records[0] if len(records) == 1 else None

    def contact_by_id(self, contact_id):
        out = self._request(
            "GET", f"Contacts/{contact_id}",
            params={"fields": "id,Account_Name,First_Name,Last_Name,Email"},
        )
        rows = out.get("data", [])
        return rows[0] if rows else None

    def _load_users(self):
        if self._users is not None:
            return
        self._users, self._user_names = {}, {}
        page = 1
        while True:
            out = self._request(
                "GET", "users",
                params={"type": "ActiveUsers", "page": page, "per_page": 200},
            )
            for u in out.get("users", []):
                self._users[(u.get("email") or "").lower()] = u["id"]
                name = logic_norm_text(u.get("full_name") or u.get("name"))
                if name:   # a name shared by two users is ambiguous: never match it
                    self._user_names[name] = None if name in self._user_names else u["id"]
            if not out.get("info", {}).get("more_records"):
                break
            page += 1

    def find_user_id(self, email):
        self._load_users()
        return self._users.get((email or "").lower())

    def find_user_id_by_name(self, name):
        """Exact (case/punctuation-insensitive) full-name match on an active user."""
        self._load_users()
        return self._user_names.get(logic_norm_text(name))

    def _deal_cols(self):
        df = self.cfg.deal_fields or {}
        cols = ["id", "Deal_Name", "Created_Time", "Stage", "Owner"]
        for extra in [df.get("practice_areas")] + [
                a.strip() for a in (df.get("owners") or "").split(",")]:
            if extra and extra not in cols:
                cols.append(extra)
        return ", ".join(cols)

    def deals_for_contact(self, contact_id):
        return self.coql(
            f"select {self._deal_cols()} from Deals "
            f"where Contact_Name = '{esc_coql(contact_id)}' limit 200"
        )

    def deals_for_account(self, account_id):
        return self.coql(
            f"select {self._deal_cols()} from Deals "
            f"where Account_Name = '{esc_coql(account_id)}' limit 200"
        )

    def deals_by_name(self, term):
        """Deals whose name contains the term (used when no Contact/Account matched)."""
        return self.coql(
            f"select {self._deal_cols()} from Deals "
            f"where Deal_Name like '%{esc_coql(term)}%' limit 200"
        )

    def find_account_by_name(self, account_name):
        """Return an Account only when its exact name has one match."""
        if not account_name:
            return None
        rows = self.coql(
            "select id, Account_Name from Accounts where Account_Name = "
            f"'{esc_coql(account_name)}' limit 2"
        )
        return rows[0] if len(rows) == 1 else None

    # ---- Referrals module --------------------------------------------------
    @property
    def _m(self):
        return self.cfg.referrals_module

    @property
    def _f(self):
        return self.cfg.fields

    def referral_exists_for_message(self, internet_message_id):
        q = (f"select id from {self._m} where {self._f['message_id']} = "
             f"'{esc_coql(internet_message_id)}' limit 1")
        return bool(self.coql(q))

    def find_referral_by_key(self, key):
        q = (f"select id from {self._m} where {self._f['source_key']} = "
             f"'{esc_coql(key)}' limit 1")
        rows = self.coql(q)
        return rows[0] if rows else None

    def find_recent_referral(self, base_key, since):
        """A referral for the same partner and client (the stored key starts with
        `base_key`) dated on or after `since`."""
        q = (f"select id from {self._m} where (({self._f['source_key']} like "
             f"'{esc_coql(base_key)}-%') and ({self._f['date']} >= '{esc_coql(since)}')) limit 1")
        rows = self.coql(q)
        return rows[0] if rows else None

    def find_recent_referral_for_client(self, contact_id, email, since):
        """Any referral for this client (matched Contact, or the unmatched email) dated on
        or after `since`, whoever the partner is. One simple query per condition, because
        COQL rejected an `or` across these fields."""
        F = self._f
        conds = []
        if contact_id and F.get("client_contact"):
            conds.append(f"{F['client_contact']} = '{esc_coql(contact_id)}'")
        if email and F.get("client_email_u"):
            conds.append(f"{F['client_email_u']} = '{esc_coql(email)}'")
        for c in conds:
            q = (f"select id from {self._m} where (({c}) and "
                 f"({F['date']} >= '{esc_coql(since)}')) limit 1")
            rows = self.coql(q)
            if rows:
                return rows[0]
        return None

    def deal_is_linked(self, deal_id):
        q = (f"select id from {self.cfg.deal_linking_module} "
             f"where {self.cfg.deal_child_lookup} = "
             f"'{esc_coql(deal_id)}' limit 1")
        return bool(self.coql(q))

    # ---- reads for the Referring Partner summary ----------------------------
    @staticmethod
    def _lookup_id(row, key):
        v = row.get(key)
        if isinstance(v, dict):
            return v.get("id")
        return str(v) if v else row.get(f"{key}.id")

    @staticmethod
    def _quoted(ids):
        return ", ".join(f"'{esc_coql(i)}'" for i in ids)

    def partner_referral_ids(self, partner_id):
        c = self.cfg
        rows = self.coql(
            f"select {c.partner_link_referral_lookup} from {c.partner_linking_module} "
            f"where {c.partner_link_partner_lookup} = '{esc_coql(partner_id)}' limit 200")
        ids = [self._lookup_id(r, c.partner_link_referral_lookup) for r in rows]
        return list(dict.fromkeys(i for i in ids if i))

    def referral_dates(self, referral_ids):
        key = self.cfg.fields["date"]
        out = []
        for i in range(0, len(referral_ids), 50):
            rows = self.coql(
                f"select id, {key} from {self._m} "
                f"where id in ({self._quoted(referral_ids[i:i + 50])}) limit 200")
            out += [r.get(key) for r in rows]
        return [d for d in out if d]

    def deal_ids_for_referrals(self, referral_ids):
        c = self.cfg
        out = []
        for i in range(0, len(referral_ids), 50):
            rows = self.coql(
                f"select {c.deal_child_lookup} from {c.deal_linking_module} "
                f"where {c.deal_link_parent_lookup} in "
                f"({self._quoted(referral_ids[i:i + 50])}) limit 200")
            out += [self._lookup_id(r, c.deal_child_lookup) for r in rows]
        return list(dict.fromkeys(i for i in out if i))

    def _deal_summary_cols(self):
        """Columns for linked Deals: what the stats need, plus the owners and the client
        Contact and Account that the daily sync copies onto the referral."""
        cols = ["id", "Deal_Name", "Stage", "Amount", "Owner", "Contact_Name", "Account_Name"]
        for extra in ((self.cfg.deal_fields or {}).get("owners") or "").split(","):
            extra = extra.strip()
            if extra and extra not in cols:
                cols.append(extra)
        return ", ".join(cols)

    def deals_by_ids(self, deal_ids):
        out = []
        for i in range(0, len(deal_ids), 50):
            out += self.coql(
                f"select {self._deal_summary_cols()} from Deals "
                f"where id in ({self._quoted(deal_ids[i:i + 50])}) limit 200")
        return out

    def all_referring_partner_ids(self, cap=2000):
        ids, offset = [], 0
        while offset < cap:
            rows = self.coql(
                f"select id from {self._pm} where id is not null "
                f"limit {offset}, 200")
            ids += [r["id"] for r in rows]
            if len(rows) < 200:
                break
            offset += 200
        return ids

    def upsert_referral(self, fields):
        out = self._request(
            "POST", f"{self._m}/upsert",
            json={"data": [fields], "duplicate_check_fields": [self._f["source_key"]]},
        )
        item = out["data"][0]
        if item.get("code") != "SUCCESS":
            raise ZohoError(f"Upsert failed: {item}")
        return {"id": item["details"]["id"], "action": item.get("action")}

    def update_referral(self, record_id, fields):
        out = self._request(
            "PUT", self._m, json={"data": [{"id": record_id, **fields}]}
        )
        item = out["data"][0]
        if item.get("code") != "SUCCESS":
            raise ZohoError(f"Update failed: {item}")

    # ---- Referring Partners module ----------------------------------------
    @property
    def _pm(self):
        return self.cfg.referring_partners_module

    @property
    def _pf(self):
        return self.cfg.partner_fields

    def _partner_rows(self, clause):
        extra = f", {self._pf['practice_areas']}" if self._pf.get("practice_areas") else ""
        return self.coql(
            f"select id, {self._pf['account']}, {self._pf['name']}{extra} "
            f"from {self._pm} where {clause} limit 2"
        )

    def find_referring_partner(self, account_id=None, email=None, name=None):
        """Find one partner by its Account, then unmatched email, then name."""
        checks = []
        if account_id:
            checks.append(f"{self._pf['account']} = '{esc_coql(account_id)}'")
        if email:
            checks.append(f"{self._pf['email_u']} = '{esc_coql(email)}'")
        elif name:
            checks.append(f"{self._pf['name']} = '{esc_coql(name)}'")
        for clause in checks:
            rows = self._partner_rows(clause)
            if len(rows) == 1:
                return rows[0]
            if len(rows) > 1:
                raise ZohoError(
                    "Multiple Referring Partner records match; refusing to create "
                    "another partner or associate the referral ambiguously"
                )
        return None

    def create_referring_partner(self, fields):
        out = self._request("POST", self._pm, json={"data": [fields]})
        item = out["data"][0]
        if item.get("code") != "SUCCESS":
            raise ZohoError(f"Referring Partner create failed: {item}")
        return {"id": item["details"]["id"], "action": "insert"}

    def update_referring_partner(self, record_id, fields):
        out = self._request(
            "PUT", self._pm, json={"data": [{"id": record_id, **fields}]}
        )
        item = out["data"][0]
        if item.get("code") != "SUCCESS":
            raise ZohoError(f"Referring Partner update failed: {item}")

    def referring_partner_has_referral(self, partner_id, referral_id):
        out = self._request(
            "GET", f"{self._pm}/{partner_id}/{self._pf['referrals_related_list']}",
            params={"fields": "id"},
        )
        return any(str(row.get("id")) == str(referral_id)
                   for row in out.get("data", []))

    def link_referring_partner_to_referral(self, partner_id, referral_id):
        if self.referring_partner_has_referral(partner_id, referral_id):
            return False
        relation = {
            "id": partner_id,
            self._pf["referrals"]: [
                {self._pf["referral_link"]: {"id": referral_id}}
            ],
        }
        try:
            out = self._request("PUT", self._pm, json={"data": [relation]})
        except ZohoError as exc:
            # Zoho already holds this association (the related-list check can miss it).
            if "DUPLICATE_LINKING_DATA" in str(exc):
                return False
            raise
        item = out["data"][0]
        if item.get("code") != "SUCCESS":
            if item.get("code") == "DUPLICATE_LINKING_DATA":
                return False
            raise ZohoError(f"Referring Partner link failed: {item}")
        return True

    def referrals_by_outcome(self, outcome):
        """Referrals whose Outcome is exactly this value (id, Outcome and the client
        Contact and Account, which the daily sync fills in from the linked Deals)."""
        f = self._f
        cols = ["id", f["outcome"]] + [f[k] for k in ("client_contact", "client_account") if f.get(k)]
        return self.coql(
            f"select {', '.join(cols)} from {self._m} "
            f"where {f['outcome']} = '{esc_coql(outcome)}' limit 200")

    def referral_owners(self, referral_id):
        """The referral's Referral owners as Zoho returns them (read from the record,
        because COQL cannot select a multi-user field)."""
        key = self._f.get("owner")
        if not key:
            return []
        got = self._request("GET", f"{self._m}/{referral_id}", params={"fields": key})
        return ((got.get("data") or [{}])[0]).get(key) or []

    def referrals_needing_links(self, since=None):
        """Referrals the retry should look at: a Contact or Account still unlinked, or
        still Open and no older than `since` (so Deals that appear later can still be
        added).

        Zoho's query language can neither select nor test the multi-value fields
        (Related Deals, Referral Owners), and it rejects deeply nested brackets, so each
        condition is sent as its own simple query (one query per condition) and the rows
        are merged. The Deal check is not needed here, because the Deal search skips Deals
        already linked. Each row's existing owners are read from the record itself. A
        Referral whose owners cannot be read is left out for this run, so its owners are
        never overwritten."""
        f = self._f
        keys = ["direction", "date", "partner_account", "client_account",
                "partner_contact", "client_contact", "partner_email_u",
                "client_email_u", "partner_org_u", "client_org_u", "client_contact_u",
                "outcome", "partner_user", "record_owner", "tracker_marked",
                "practice_areas"]
        cols = ", ".join(["id"] + [f[k] for k in keys if f.get(k)])
        conds = [f"{f[k]} is null" for k in
                 ("partner_contact", "client_contact", "partner_account", "client_account")]
        for value in (self.cfg.outcome_values["open"], self.cfg.outcome_values["won"],
                      self.cfg.outcome_values["lost"]):
            if since:
                conds.append(f"(({f['outcome']} = '{esc_coql(value)}') and ({f['date']} >= '{since}'))")
            else:
                conds.append(f"{f['outcome']} = '{esc_coql(value)}'")
        seen, rows = set(), []
        for cond in conds:
            for r in self.coql(f"select {cols} from {self._m} where {cond} limit 200"):
                if r["id"] not in seen:
                    seen.add(r["id"])
                    rows.append(r)
        rows = rows[:200]
        owner_key = f.get("owner")
        if not owner_key:
            return rows
        out = []
        for r in rows:
            try:
                got = self._request("GET", f"{self._m}/{r['id']}",
                                    params={"fields": owner_key})
                r[owner_key] = ((got.get("data") or [{}])[0]).get(owner_key) or []
            except ZohoError:
                log.exception("Owners of referral %s could not be read; skipped this run",
                              r.get("id"))
                continue
            out.append(r)
        return out