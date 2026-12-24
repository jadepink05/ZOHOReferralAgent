"""Find the Deal that belongs to a referral's client. Shared by the poller and the
daily retry so both use the same rules."""
from . import logic


def find_deals(zoho, cfg, ref_date, owner_ids, contact_id=None, account_id=None,
               name_terms=(), tracked=False):
    """All Deals that belong to the referral's client, newest first (at most
    cfg.max_deals_per_referral). The first step that finds any wins. Always inside the date
    window and never a Deal that is already linked to a referral; Deals owned by one of the
    referral's firm owners are preferred:
      1. Deals of the client Contact;
      2. Deals of the client Account (owner must match, unless the deal tracker was
         marked on the email, because then the Deal is expected to exist);
      3. Deals whose name contains the client's organisation / person name (owner must
         match, because a name match alone is weak)."""
    def pick(deals, strict):
        return logic.pick_deals(
            deals, ref_date, zoho.deal_is_linked,
            cfg.deal_days_before, cfg.deal_days_after,
            owner_id=owner_ids, require_owner=strict,
            owners_of=lambda d: deal_owner_ids(cfg, d))

    cap = max(1, cfg.max_deals_per_referral)
    if contact_id:
        found = pick(zoho.deals_for_contact(contact_id), False)
        if found:
            return found[:cap]
    if account_id:
        found = pick(zoho.deals_for_account(account_id), not tracked)
        if found:
            return found[:cap]
    seen = set()
    for term in name_terms:
        term = (term or "").strip()
        if len(term) < 4 or term.lower() in seen:
            continue
        seen.add(term.lower())
        found = pick(zoho.deals_by_name(term), True)
        if found:
            return found[:cap]
    return []


def practice_areas(cfg, deals):
    """Practice areas of the Deals (from the configured Deal field), no duplicates."""
    field = (cfg.deal_fields or {}).get("practice_areas")
    if not field:
        return []
    values = [d.get(field) for d in deals]
    return logic.merge_lines("", values).split("\n") if logic.area_values(values) else []


def add_partner_practice_areas(zoho, cfg, partner_record, areas):
    """Merge areas into the partner's multi-line Practice Areas. Returns True if changed."""
    key = (cfg.partner_fields or {}).get("practice_areas")
    if not key or not areas or not partner_record:
        return False
    before = logic.merge_lines(partner_record.get(key), [])
    merged = logic.merge_lines(partner_record.get(key), areas)
    if merged == before and partner_record.get(key) is not None:
        return False
    zoho.update_referring_partner(partner_record["id"], {key: merged})
    return True


def _ids_in(value, keys=()):
    """User/record ids in a Zoho value: {"id":..}, a list of those, or link entries like
    {"Referral_owners": {"id": ..}, "id": <link row id>} (the nested id under one of
    `keys` wins over the link row's own id)."""
    if isinstance(value, dict):
        value = [value]
    out = []
    for v in value or []:
        if not isinstance(v, dict):
            continue
        inner = next((v[k] for k in keys if isinstance(v.get(k), dict) and v[k].get("id")), None)
        i = (inner or v).get("id")
        if i:
            out.append(str(i))
    return out


def owner_link_key(cfg):
    return cfg.owner_link_field or cfg.fields.get("owner")


def owner_entries(cfg, ids):
    """Value for the multi-user Referral owners field: [{key: {"id": user}}, ...]."""
    key = owner_link_key(cfg)
    return [{key: {"id": str(i)}} for i in ids]


def deal_owner_ids(cfg, deal):
    """Every firm owner on the Deal, from the configured Deal user field(s)."""
    out = []
    for api in ((cfg.deal_fields or {}).get("owners") or "Owner").split(","):
        for i in _ids_in(deal.get(api.strip())):
            if i not in out:
                out.append(i)
    return out


def merge_ids(*groups):
    """Ordered union of user ids (first occurrence wins)."""
    out = []
    for g in groups:
        for i in g:
            if i and str(i) not in out:
                out.append(str(i))
    return out