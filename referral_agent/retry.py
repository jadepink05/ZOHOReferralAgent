"""Daily job. The proposal agent adds Contacts and Deals after the referral email,
so go back over open referrals and link whatever has appeared:
Contacts (by the saved unmatched email), then Accounts, then the Deal."""
import logging
from datetime import date, timedelta

from .dealmatch import (_ids_in, add_partner_practice_areas, deal_owner_ids, find_deals,
                        merge_ids, owner_entries, owner_link_key, practice_areas)
from . import logic
from .partnerstats import refresh_all_partners

log = logging.getLogger("referral_agent")


def _id(value):
    return (value or {}).get("id") if isinstance(value, dict) else None


def _update_partner_areas(zoho, cfg, account_id, r, areas):
    """Add the areas to the Referring Partner record of this referral. A failure here
    never stops the referral update."""
    F = cfg.fields
    try:
        record = zoho.find_referring_partner(
            account_id=account_id, email=r.get(F["partner_email_u"]),
            name=r.get(F["partner_org_u"]))
        add_partner_practice_areas(zoho, cfg, record, areas)
    except Exception:
        log.exception("Partner practice areas not updated for referral %s", r.get("id"))


def _owner_changes(cfg, raw, have, desired):
    """Zoho adds the entries sent for a multi-user field and rejects one that already
    exists, so send only the owners to add, and remove each owner that is no longer wanted
    by its link row id ({"id": link row, "_delete": null})."""
    key = owner_link_key(cfg)
    changes = [{key: {"id": i}} for i in desired if i not in have]
    for entry in raw or []:
        if not isinstance(entry, dict):
            continue
        uid = (_ids_in([entry], (key,)) or [None])[0]
        link_id = str(entry.get("id") or "")
        if uid and uid not in desired and link_id and link_id != uid:
            changes.append({"id": link_id, "_delete": None})
    return changes


def refresh_from_deals(zoho, cfg):
    """Keep every Incoming referral in step with its linked Deals. For each referral that
    has Deals (and is not Not Tracked):
      - Outcome: Converted when every Deal is won, Lost when every Deal is lost, Open while
        any Deal is still in play (see logic.outcome_for);
      - Referral owners: exactly the Deals' owners, one per Deal, so a referral has more
        than one owner only when it has more than one Deal;
      - client: an empty client Contact or Account is filled from the Deals, when all the
        Deals agree on one.
    A referral with no Deals is left alone. Returns the number of changes of each kind."""
    F = cfg.fields
    O = cfg.outcome_values
    counts = {"outcomes": 0, "owners": 0, "clients": 0}
    seen = set()
    for current in (O["open"], O["won"], O["lost"]):
        for r in zoho.referrals_by_outcome(current):
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            try:
                deal_ids = zoho.deal_ids_for_referrals([r["id"]])
                if not deal_ids:
                    continue
                deals = zoho.deals_by_ids(deal_ids)
                updates, kinds = {}, []

                new = logic.outcome_for(cfg, [d.get("Stage") for d in deals]) if F.get("outcome") else None
                if new and new != current:
                    updates[F["outcome"]] = new
                    kinds.append("outcomes")

                desired = merge_ids(*[deal_owner_ids(cfg, d) for d in deals])
                if desired and F.get("owner"):
                    try:
                        raw = zoho.referral_owners(r["id"])
                        have = _ids_in(raw, (owner_link_key(cfg),))
                    except Exception:
                        log.exception("Owners of referral %s could not be read", r["id"])
                        raw, have = None, None
                    if have is not None and set(have) != set(desired):
                        updates[F["owner"]] = _owner_changes(cfg, raw, have, desired)
                        for k in ("record_owner", "partner_user"):
                            if F.get(k):
                                updates[F[k]] = {"id": desired[0]}
                        kinds.append("owners")

                contacts = {_id(d.get("Contact_Name")) for d in deals} - {None}
                accounts = {_id(d.get("Account_Name")) for d in deals} - {None}
                filled = False
                if len(contacts) == 1 and not _id(r.get(F["client_contact"])):
                    updates[F["client_contact"]] = {"id": next(iter(contacts))}
                    updates[F["client_contact_u"]] = None
                    updates[F["client_email_u"]] = None
                    filled = True
                if len(accounts) == 1 and not _id(r.get(F["client_account"])):
                    updates[F["client_account"]] = {"id": next(iter(accounts))}
                    updates[F["client_org_u"]] = None
                    filled = True
                if filled:
                    kinds.append("clients")

                updates = {k: v for k, v in updates.items() if k}
                if updates:
                    zoho.update_referral(r["id"], updates)
                    for k in kinds:
                        counts[k] += 1
            except Exception:
                log.exception("Referral %s not refreshed from its Deals", r.get("id"))
    return counts


def refresh_outcomes(zoho, cfg):
    """Run the Deal sync above and return how many Outcomes changed. The owner and client
    changes are logged."""
    counts = refresh_from_deals(zoho, cfg)
    if counts["owners"] or counts["clients"]:
        log.info("Referral owners synced from Deals: %s; client filled from Deals: %s",
                 counts["owners"], counts["clients"])
    return counts["outcomes"]


def run_retry(cfg, zoho):
    F = cfg.fields
    updated = 0
    since = (date.today() - timedelta(days=cfg.deal_days_after)).isoformat()
    for r in zoho.referrals_needing_links(since):
        updates = {}
        sides = {}
        for side in ("partner", "client"):
            contact_id = _id(r.get(F[f"{side}_contact"]))
            account_id = _id(r.get(F[f"{side}_account"]))
            email_u = r.get(F[f"{side}_email_u"])
            org_u = r.get(F[f"{side}_org_u"])

            if not contact_id and email_u:
                c = zoho.find_contact_by_email(email_u)
                if c:
                    contact_id = c["id"]
                    updates[F[f"{side}_contact"]] = {"id": c["id"]}
                    updates[F[f"{side}_contact_u"]] = None
                    updates[F[f"{side}_email_u"]] = None
                    acct = c.get("Account_Name") or {}
                    if not account_id and acct.get("id"):
                        account_id = acct["id"]
                        updates[F[f"{side}_account"]] = {"id": account_id}
                        updates[F[f"{side}_org_u"]] = None
            if not account_id and org_u:
                a = zoho.find_account_by_name(org_u)
                if a:
                    account_id = a["id"]
                    updates[F[f"{side}_account"]] = {"id": account_id}
                    updates[F[f"{side}_org_u"]] = None
            sides[side] = (contact_id, account_id)

        new_deals = []
        if r.get(F["direction"]) == "Incoming" and r.get(F["date"]):
            # Deals that appeared since (the proposal tool creates them from the email
            # trail). Deals already linked to any referral are skipped, so only new ones
            # are added, up to the cap.
            contact_id, account_id = sides["client"]
            existing = _ids_in(r.get(F["owner"]), (owner_link_key(cfg),))
            new_deals = find_deals(
                zoho, cfg, date.fromisoformat(r[F["date"]]), existing,
                contact_id=contact_id, account_id=account_id,
                name_terms=(r.get(F["client_org_u"]), r.get(F["client_contact_u"])),
                tracked=bool(F.get("tracker_marked") and r.get(F["tracker_marked"])))
            if new_deals:
                updates[F["deal"]] = [{cfg.deal_child_lookup: {"id": d["id"]}} for d in new_deals]
                areas = practice_areas(cfg, new_deals)
                if areas and F.get("practice_areas"):
                    updates[F["practice_areas"]] = logic.merge_lines(
                        r.get(F["practice_areas"]), areas)
                # the owners follow the Deals; refresh_outcomes below syncs them
                if areas and cfg.partner_fields.get("practice_areas") and sides["partner"][1]:
                    _update_partner_areas(zoho, cfg, sides["partner"][1], r, areas)

        updates = {k: v for k, v in updates.items() if k}   # drop switched-off fields
        if updates:
            zoho.update_referral(r["id"], updates)
            updated += 1
    log.info("Retry finished, %s referrals updated", updated)
    try:    # Deals change over time: refresh Outcome, owners and client from them
        log.info("Outcome refresh: %s referrals changed", refresh_outcomes(zoho, cfg))
    except Exception:
        log.exception("Outcome refresh failed")
    try:    # deal stages change over time, so refresh every partner's summary daily
        refresh_all_partners(zoho, cfg)
    except Exception:
        log.exception("Partner stats refresh failed")
    return updated