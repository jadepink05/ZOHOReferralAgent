"""Referring Partner summary fields (Total Referrals, Total Deals, Converted Deals,
Won Deal Value, Last Referral Date, Deals Summary).

They are worked out from the Referrals linked to the partner and the Deals linked to
those Referrals, then written to the partner. Deal stages change over time, so the daily
`retry` job (and `python run.py stats`) refreshes every partner, and a partner is also
refreshed right after a Referral is linked to it. The agent never writes to Deals."""
import logging

log = logging.getLogger("referral_agent")

STAT_KEYS = ("total_referrals", "total_deals", "converted_deals",
             "won_deal_value", "last_referral_date", "deals_summary")
MAX_SUMMARY_LINES = 30


def _amount(deal):
    try:
        return float(deal.get("Amount") or 0)
    except (TypeError, ValueError):
        return 0.0


def compute_stats(cfg, referral_dates, deals, referral_count=None):
    """Return {partner field API name: value} for every summary field that is switched on."""
    won = {s.strip().lower() for s in cfg.won_stages}
    converted = [d for d in deals if (d.get("Stage") or "").strip().lower() in won]
    lines = []
    for d in sorted(deals, key=lambda d: (d.get("Deal_Name") or d["id"]).lower()):
        amount = _amount(d)
        lines.append(f"{d.get('Deal_Name') or d['id']} | {d.get('Stage') or '-'}"
                     + (f" | {amount:,.0f}" if amount else ""))
    if len(lines) > MAX_SUMMARY_LINES:
        extra = len(lines) - MAX_SUMMARY_LINES
        lines = lines[:MAX_SUMMARY_LINES] + [f"... and {extra} more"]
    dates = sorted(str(d)[:10] for d in referral_dates if d)
    values = {
        "total_referrals": referral_count if referral_count is not None else len(referral_dates),
        "total_deals": len(deals),
        "converted_deals": len(converted),
        "won_deal_value": round(sum(_amount(d) for d in converted), 2),
        "last_referral_date": dates[-1] if dates else None,
        "deals_summary": "\n".join(lines),
    }
    PF = cfg.partner_fields or {}
    return {PF[k]: values[k] for k in STAT_KEYS if PF.get(k)}


def refresh_partner_stats(zoho, cfg, partner_id, extra_referral_ids=()):
    """Recalculate and write one partner's summary fields. Returns what was written.
    extra_referral_ids covers a Referral that was just saved, in case Zoho has not
    shown its link yet."""
    PF = cfg.partner_fields or {}
    if not any(PF.get(k) for k in STAT_KEYS):
        return {}
    referral_ids = list(dict.fromkeys(
        list(zoho.partner_referral_ids(partner_id)) + [i for i in extra_referral_ids if i]))
    dates = zoho.referral_dates(referral_ids) if referral_ids else []
    deal_ids = zoho.deal_ids_for_referrals(referral_ids) if referral_ids else []
    deals = zoho.deals_by_ids(deal_ids) if deal_ids else []
    stats = compute_stats(cfg, dates, deals, referral_count=len(referral_ids))
    if stats:
        zoho.update_referring_partner(partner_id, stats)
    return stats


def refresh_all_partners(zoho, cfg):
    """Refresh every Referring Partner. One failure never stops the others.
    Returns (refreshed, failed)."""
    done = failed = 0
    for pid in zoho.all_referring_partner_ids():
        try:
            refresh_partner_stats(zoho, cfg, pid)
            done += 1
        except Exception:
            failed += 1
            log.exception("Partner stats failed for %s", pid)
    log.info("Partner stats refreshed: %s ok, %s failed", done, failed)
    return done, failed