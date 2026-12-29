import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import logic
from .partnerstats import refresh_partner_stats
from .dealmatch import (add_partner_practice_areas, deal_owner_ids, find_deals,
                        merge_ids, owner_entries, practice_areas)

log = logging.getLogger("referral_agent")
IST = ZoneInfo("Asia/Kolkata")


class Processor:
    """Turns one alias email into zero or more Referral records.

    Typical mail: a partner refers one or more clients, a firm person forwards it
    to the alias, usually marking the deal tracker (proposal tool) too.

      * firm owner (a Zoho USER): the internal From person, else the owner the
        email names (AI), else an internal To/Cc person. Domain decides what is internal.
      * Partner / client: organisations go to Account lookups, people named in the trail
        go to Contact lookups (exact email). Nothing found: kept as text in the
        "unmatched" fields.
      * An EXTERNAL From means the partner wrote directly: the From person is the partner.
      * Deal: matched from the same fields (see dealmatch.py). Its practice areas are
        copied to the Referral, and its owner is used if no owner came from the email.

    `zoho` and `extract` are passed in so they can be replaced in tests.
    The agent never creates Contacts, Accounts, Leads or Deals."""

    def __init__(self, cfg, zoho, extract):
        self.cfg = cfg
        self.zoho = zoho
        self.extract = extract

    def process_message(self, msg):
        msg_id = msg["internet_message_id"]
        if self.zoho.referral_exists_for_message(msg_id):
            return [{"status": "skipped", "reason": "already processed"}]

        text = logic.build_email_text(msg, self.cfg.max_body_chars, self.cfg.internal_domains)
        extracted = self.extract(text)
        results = []
        for item in extracted.get("referrals", []):
            try:
                results.append(self._process_item(msg, text, item))
            except Exception:
                log.exception("Failed on one referral in message %s", msg_id)
                results.append({"status": "failed"})
        if not results:
            results.append({"status": "skipped", "reason": "no referral found"})
        return results

    # ---- helpers -----------------------------------------------------------
    def _set(self, fields, key, value):
        """Write a field only if it is configured (empty API name switches it off)."""
        api = self.cfg.fields.get(key)
        if api:
            fields[api] = value

    def _is_external_sender(self, msg):
        sender = logic.norm_email(msg["from"])
        return bool(sender) and not logic.is_internal(sender, self.cfg.internal_domains)

    def _owner_user_ids(self, msg, item, text):
        """firm owners as Zoho user ids (there can be several, in this order):
        the internal From person, then each owner the AI found in the email (by email,
        which must appear in the email, else by exact full name of one active user).
        If that gives nobody, the first internal To, then Cc, person who is a Zoho user.
        The alias mailbox and the deal tracker address are never owners."""
        cfg = self.cfg
        skip = {logic.norm_email(x) for x in [cfg.mailbox, *cfg.deal_tracker_addresses] if x}
        pool = logic.owner_candidates(msg, cfg.internal_domains, exclude=list(skip))
        sender = logic.norm_email(msg["from"])
        ids = []
        if sender in pool:
            ids = merge_ids(ids, [self.zoho.find_user_id(sender)])
        for who in item.get("firm_owners") or []:
            email = logic.norm_email((who or {}).get("email"))
            uid = None
            if (email and logic.EMAIL_RE.fullmatch(email) and email in text.lower()
                    and email not in skip and logic.is_internal(email, cfg.internal_domains)):
                uid = self.zoho.find_user_id(email)
            if not uid and (who or {}).get("name"):
                uid = self.zoho.find_user_id_by_name(who["name"])
            ids = merge_ids(ids, [uid])
        if not ids:
            for e in pool:
                uid = self.zoho.find_user_id(e)
                if uid:
                    return [uid]
        return ids

    def _write_owners(self, fields, ids):
        """Referral owners is a multi-user field (a list); the single-user fields take
        the first owner."""
        if not ids:
            return
        self._set(fields, "owner", owner_entries(self.cfg, ids))
        for k in ("partner_user", "record_owner"):
            self._set(fields, k, {"id": ids[0]})

    def _side_from_ai(self, item, prefix, text):
        """(email, name, organisation) the AI found for 'partner' or 'client'.
        An internal person is never a partner or client: that whole side is dropped."""
        domains = self.cfg.internal_domains
        raw = item.get(f"{prefix}_email")
        if logic.is_internal(raw, domains):
            return None, None, None
        # The alias mailbox and the proposal-tool address are plumbing, never a
        # partner or client, even when their domain is not listed as internal.
        plumbing = {logic.norm_email(a) for a in
                    (self.cfg.mailbox, *self.cfg.deal_tracker_addresses) if a}
        if raw and logic.norm_email(raw) in plumbing:
            return None, None, None
        return (logic.clean_email(raw, text, domains),
                item.get(f"{prefix}_name"), item.get(f"{prefix}_organisation"))

    def _partner_from_sender(self, msg, item, text):
        """Direct email from an external person: the From person is the partner.
        The AI's name/organisation are used only if it named this same address."""
        email = logic.clean_email(msg["from"], text, self.cfg.internal_domains)
        ai_same = logic.norm_email(item.get("partner_email")) == logic.norm_email(msg["from"])
        name = (item.get("partner_name") if ai_same else None) or (msg.get("from_name") or None)
        org = item.get("partner_organisation") if ai_same else None
        return email, name, org

    def _resolve(self, email, org):
        """Find the Contact by exact email, then its Account (or an exact Account
        name match on the organisation named in the email)."""
        contact = self.zoho.find_contact_by_email(email) if email else None
        account = (contact or {}).get("Account_Name") or {}
        account_id, account_name = account.get("id"), account.get("name")
        if not account_id and org:
            found = self.zoho.find_account_by_name(org)
            if found:
                account_id = found["id"]
                account_name = found.get("Account_Name") or org
        return {"contact": contact, "account_id": account_id, "account_name": account_name}

    def _apply_side(self, fields, side, prefix, name, email, org):
        """Contact lookup when matched, else the raw name and email as text.
        Account lookup when matched, else the organisation as text.
        Returns the best organisation label."""
        if side["contact"]:
            self._set(fields, f"{prefix}_contact", {"id": side["contact"]["id"]})
        else:
            self._set(fields, f"{prefix}_contact_u", name)
            self._set(fields, f"{prefix}_email_u", email)
        if side["account_id"]:
            self._set(fields, f"{prefix}_account", {"id": side["account_id"]})
        elif org:
            self._set(fields, f"{prefix}_org_u", org)
        return side["account_name"] or org

    # ---- one referral ------------------------------------------------------
    def _process_item(self, msg, text, item):
        cfg, F = self.cfg, self.cfg.fields
        direction = item.get("direction")
        if direction not in ("Incoming", "Outgoing"):
            return {"status": "skipped", "reason": "direction unclear"}

        external = self._is_external_sender(msg)
        if external:
            p_email, p_name, p_org = self._partner_from_sender(msg, item, text)
        else:
            p_email, p_name, p_org = self._side_from_ai(item, "partner", text)
        c_email, c_name, c_org = self._side_from_ai(item, "client", text)

        partner_known = bool(p_email or p_name)
        if not (c_email or c_name):
            return {"status": "skipped", "reason": "partner or client missing"}
        # A client introduced without a named partner is still saved (Incoming only), so a
        # person can complete it. ALLOW_MISSING_PARTNER=false skips these instead.
        if not partner_known and not (cfg.allow_missing_partner and direction == "Incoming"):
            return {"status": "skipped", "reason": "partner or client missing"}
        if p_email and p_email == c_email:
            return {"status": "skipped", "reason": "partner and client are the same person"}

        p_id = logic.identity(p_email, p_name, p_org) if partner_known else ""
        c_id = logic.identity(c_email, c_name, c_org)
        legacy_key = logic.build_source_key(direction, p_id, c_id, msg["conversation_id"])
        if self.zoho.find_referral_by_key(legacy_key):
            return {"status": "exists"}

        ref_date = datetime.fromisoformat(
            msg["received"].replace("Z", "+00:00")
        ).astimezone(IST).date()

        # The same partner referring the same client again inside the window (a resend, or
        # two staff forwarding the same email) is one referral, whatever the conversation.
        base = logic.base_key(direction, p_id, c_id)
        since = (ref_date - timedelta(days=cfg.duplicate_window_days)).isoformat()
        client = None
        if partner_known:
            dup = self.zoho.find_recent_referral(base, since)
        else:
            # no partner to compare, so any recent referral for this client (whoever the
            # partner is) is this one
            client = self._resolve(c_email, c_org)
            dup = (self.zoho.find_recent_referral_for_client(
                       (client["contact"] or {}).get("id"), c_email, since)
                   or self.zoho.find_recent_referral(base, since))
        if dup:
            return {"status": "exists", "id": dup.get("id")}

        if partner_known:
            # an earlier email introduced this client without a partner: fill the partner in
            # on that referral instead of creating a second one
            blank = self.zoho.find_recent_referral(logic.base_key(direction, "", c_id), since)
            if blank:
                return self._fill_blank_partner(
                    blank["id"], msg, item, text, base, ref_date,
                    (p_email, p_name, p_org), (c_email, c_name, c_org))
        key = f"{base}-{ref_date.isoformat()}"

        email_owner_ids = self._owner_user_ids(msg, item, text)
        owner_ids = list(email_owner_ids)
        tracked = logic.is_marked(msg, cfg.deal_tracker_addresses)
        fields = {
            F["direction"]: direction,
            F["outcome"]: (cfg.outcome_values["open"] if direction == "Incoming"
                           else cfg.outcome_values["not_tracked"]),
            F["date"]: ref_date.isoformat(),
            F["message_id"]: msg["internet_message_id"],
            F["conversation_id"]: msg["conversation_id"],
            F["source_key"]: key,
        }
        self._set(fields, "tracker_marked", tracked)

        partner = self._resolve(p_email, p_org) if partner_known else None
        client = client or self._resolve(c_email, c_org)
        p_label = (self._apply_side(fields, partner, "partner", p_name, p_email, p_org)
                   if partner_known else "(partner not named)")
        c_label = self._apply_side(fields, client, "client", c_name, c_email, c_org)
        fields[F["name"]] = logic.build_referral_name(
            direction, p_label or p_name or p_email, c_label or c_name or c_email, ref_date)

        deals, areas = [], []
        if direction == "Incoming":
            deals = find_deals(
                self.zoho, cfg, ref_date, email_owner_ids,
                contact_id=(client["contact"] or {}).get("id"),
                account_id=client["account_id"],
                name_terms=(c_org, client["account_name"], c_name),
                tracked=tracked)
            if deals:
                fields[F["deal"]] = [{cfg.deal_child_lookup: {"id": d["id"]}} for d in deals]
                fields[F["outcome"]] = logic.outcome_for(
                    cfg, [d.get("Stage") for d in deals]) or fields[F["outcome"]]
                areas = practice_areas(cfg, deals)
                if areas:       # multi-line text, one practice area per line
                    self._set(fields, "practice_areas", "\n".join(areas))
                # with Deals, the referral owners are the Deals' owners (one per Deal, so
                # more than one only when there is more than one Deal). The From person
                # stays only when no Deal has an owner.
                owner_ids = merge_ids(*[deal_owner_ids(cfg, d) for d in deals]) or owner_ids

        self._write_owners(fields, owner_ids)

        saved = self.zoho.upsert_referral(fields)
        saved["sender_kind"] = "external (partner)" if external else "internal"
        saved["owner_ids"] = owner_ids
        saved["deal_tracker_marked"] = tracked
        saved["deal_ids"] = [d["id"] for d in deals]
        if partner_known:
            self._attach_partner(saved, partner, p_name, p_email, p_org,
                                 owner_ids[0] if owner_ids else None, areas)
        else:
            saved["partner_missing"] = True
        return {"status": "saved", **saved}

    def _attach_partner(self, saved, partner, p_name, p_email, p_org, owner_id, areas):
        """Create or find the Referring Partner, link it and refresh its summary. A failure
        here never fails the referral, which is already saved."""
        try:
            partner_id, action = self._ensure_referring_partner(
                partner, p_name, p_email, p_org, owner_id, areas)
            self.zoho.link_referring_partner_to_referral(partner_id, saved["id"])
            saved["referring_partner_id"] = partner_id
            saved["referring_partner_action"] = action
            self._refresh_stats(partner_id, saved)
        except Exception as exc:
            log.exception("Referring Partner step failed for referral %s", saved["id"])
            saved["referring_partner_error"] = str(exc)

    def _fill_blank_partner(self, referral_id, msg, item, text, base, ref_date,
                            partner_info, client_info):
        """A referral saved without a partner gets its partner from this email."""
        F = self.cfg.fields
        p_email, p_name, p_org = partner_info
        c_email, c_name, c_org = client_info
        partner = self._resolve(p_email, p_org)
        client = self._resolve(c_email, c_org)
        direction = item.get("direction")
        upd = {F["source_key"]: f"{base}-{ref_date.isoformat()}"}
        p_label = self._apply_side(upd, partner, "partner", p_name, p_email, p_org)
        c_label = client["account_name"] or c_org
        upd[F["name"]] = logic.build_referral_name(
            direction, p_label or p_name or p_email, c_label or c_name or c_email, ref_date)
        self.zoho.update_referral(referral_id, upd)
        saved = {"id": referral_id, "action": "partner filled", "partner_filled": True}
        owner_ids = self._owner_user_ids(msg, item, text)
        self._attach_partner(saved, partner, p_name, p_email, p_org,
                             owner_ids[0] if owner_ids else None, [])
        return {"status": "updated", **saved}

    def _refresh_stats(self, partner_id, saved):
        """Update the partner's summary fields; a failure never fails the referral."""
        if str(partner_id).startswith("DRY"):
            return
        extra = [] if str(saved["id"]).startswith("DRY") else [saved["id"]]
        try:
            refresh_partner_stats(self.zoho, self.cfg, partner_id, extra)
        except Exception as exc:
            log.exception("Partner stats not updated for %s", partner_id)
            saved["partner_stats_error"] = str(exc)

    def _ensure_referring_partner(self, side, name, email, organisation, owner_id, areas=()):
        """Reuse or create the partner record (one per partner organisation).
        The partner is the external person (the From person when an external wrote
        directly, otherwise the one in the email trail), never firm staff."""
        PF = self.cfg.partner_fields
        account_id, account_name = side["account_id"], side["account_name"]
        record = self.zoho.find_referring_partner(
            account_id=account_id, email=email, name=organisation or name)

        if record:
            existing_account = (record.get(PF["account"]) or {}).get("id")
            changes = {}
            if account_id and not existing_account:
                changes.update({PF["account"]: {"id": account_id},
                                PF["email_u"]: None, PF["org_u"]: None})
            label = account_name if account_id else (organisation or name)
            if label and record.get(PF["name"]) != label:
                changes[PF["name"]] = label
            if changes:
                self.zoho.update_referring_partner(record["id"], changes)
            add_partner_practice_areas(self.zoho, self.cfg, record, areas)
            return record["id"], "existing"

        label = account_name or organisation or name or email or "Unknown partner"
        fields = {PF["name"]: label}
        if account_id:
            fields[PF["account"]] = {"id": account_id}
        else:
            if email:
                fields[PF["email_u"]] = email
            if organisation:
                fields[PF["org_u"]] = organisation
        if owner_id and PF.get("owner"):
            fields[PF["owner"]] = {"id": owner_id}
        if areas and PF.get("practice_areas"):
            fields[PF["practice_areas"]] = "\n".join(areas)
        created = self.zoho.create_referring_partner(fields)
        return created["id"], created.get("action", "insert")