"""Pure helper functions. No network calls, so they are easy to test."""
import hashlib
import re
from datetime import date, datetime, timedelta

EMAIL_RE = re.compile(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", re.I)


def norm_email(value):
    return (value or "").strip().lower()


def norm_text(value):
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", (value or "").lower()).split())


def is_internal(email, internal_domains):
    """True when the address belongs to firm / affiliate (an internal domain
    or a subdomain of one)."""
    e = norm_email(email)
    if "@" not in e:
        return False
    domain = e.rsplit("@", 1)[-1]
    for d in internal_domains:
        d = (d or "").strip().lower()
        if not d:
            continue
        if "@" in d:                      # an exact address, e.g. a test sender on Gmail
            if e == d:
                return True
        elif domain == d or domain.endswith("." + d):
            return True
    return False


def owner_candidates(msg, internal_domains, exclude=()):
    """Internal addresses that could be the firm relationship owner, best first:
    the From person, then internal To recipients, then internal Cc recipients.
    The alias mailbox itself (exclude) is never a candidate."""
    skip = {norm_email(x) for x in exclude if x}
    seen, out = set(), []
    for addr in [msg.get("from")] + list(msg.get("to") or []) + list(msg.get("cc") or []):
        e = norm_email(addr)
        if e and e not in seen and e not in skip and is_internal(e, internal_domains):
            seen.add(e)
            out.append(e)
    return out


def is_marked(msg, addresses):
    """True when one of the given addresses (e.g. the deal tracker) is in To or Cc."""
    wanted = {norm_email(a) for a in addresses if a}
    return any(norm_email(a) in wanted for a in list(msg.get("to") or []) + list(msg.get("cc") or []))


def clean_email(email, message_text, internal_domains):
    """Return the email only if it is well formed, appears word for word in
    the message, and is not one of the firm's own addresses."""
    e = norm_email(email)
    if not e or not EMAIL_RE.fullmatch(e):
        return None
    if e not in (message_text or "").lower():
        return None
    if is_internal(e, internal_domains):
        return None
    return e


def identity(email, name, org):
    """Stable identity used in the source key. Emails first, then name+org.
    Never uses Zoho IDs, so a later Contact match does not change the key."""
    e = norm_email(email)
    if e:
        return "e:" + e
    return "n:" + norm_text(name) + "|" + norm_text(org)


def build_source_key(direction, partner_id, client_id, conversation_id):
    raw = "|".join([
        (direction or "").strip().lower(),
        partner_id,
        client_id,
        (conversation_id or "").strip(),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def base_key(direction, partner_id, client_id):
    """Key of a referral without the conversation, so the same partner referring the same
    client twice (a resend, or two staff forwarding the same email) is one referral."""
    raw = "base|" + "|".join([(direction or "").strip().lower(), partner_id, client_id])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_referral_name(direction, partner_label, client_label, ref_date):
    name = (
        f"{direction} | {partner_label or 'Unknown partner'} \u2192 "
        f"{client_label or 'Unknown client'} | {ref_date:%b %Y}"
    )
    return name[:120]


def parse_dt(value):
    return datetime.fromisoformat(value)


def deal_owner_id(deal):
    return str((deal.get("Owner") or {}).get("id") or "")


def _id_set(value):
    if not value:
        return set()
    if isinstance(value, (list, tuple, set)):
        return {str(x) for x in value if x}
    return {str(value)}


def pick_deals(deals, ref_date, is_linked, days_before, days_after,
               owner_id=None, require_owner=False, owners_of=None):
    """Every Deal created inside the date window that no referral uses yet, newest first.

    owner_id is one id or several (the referral can have several firm owners).
    When some candidates are owned by one of them, only those are returned. With
    require_owner (the weaker Account-only / name matches) nothing is returned unless
    the owner matches."""
    lo = ref_date - timedelta(days=days_before)
    hi = ref_date + timedelta(days=days_after)
    candidates = []
    for d in deals:
        created = parse_dt(d["Created_Time"])
        if lo <= created.date() <= hi and not is_linked(d["id"]):
            candidates.append((created, d))
    owners = _id_set(owner_id)
    if owners:
        owners_of = owners_of or (lambda d: {deal_owner_id(d)})
        same = [c for c in candidates if owners & {str(x) for x in owners_of(c[1])}]
        if same:
            candidates = same
        elif require_owner:
            return []
    elif require_owner:
        return []
    return [c[1] for c in sorted(candidates, key=lambda c: c[0], reverse=True)]


def pick_deal(deals, ref_date, is_linked, days_before, days_after, **kw):
    """The newest Deal from pick_deals, or None."""
    found = pick_deals(deals, ref_date, is_linked, days_before, days_after, **kw)
    return found[0] if found else None


def area_values(value):
    """Practice areas from a Deal field: a string, a list of strings, or {name: ..} dicts."""
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        out = []
        for v in value:
            out += area_values(v)
        return out
    if isinstance(value, dict):
        return area_values(value.get("name") or value.get("value"))
    return [x.strip() for x in str(value).replace("\r", "").split("\n") if x.strip()]


def merge_lines(existing_text, new_values):
    """Existing multi-line text plus new values: one per line, no duplicates
    (ignoring case), order kept, nothing removed."""
    out, seen = [], set()
    for v in area_values(existing_text) + area_values(new_values):
        if v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    return "\n".join(out)


def esc_coql(value):
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def esc_criteria(value):
    out = str(value).replace("\\", "\\\\")
    for ch in "(),":
        out = out.replace(ch, "\\" + ch)
    return out


def _with_names(addresses, names):
    """'Name <address>' where the name is known, else the bare address."""
    out = []
    for a in addresses or []:
        n = (names or {}).get(norm_email(a))
        out.append(f"{n} <{a}>" if n else a)
    return ", ".join(out)


_MAILTO_RE = re.compile(r"<mailto:[^>\s]*>", re.I)
_CID_RE = re.compile(r"\[cid:[^\]]*\]", re.I)


def strip_mail_clutter(body):
    """Outlook's plain-text view adds '<mailto:addr>' after every address and
    '[cid:...]' for images. Remove them so 'Name <a@b.com<mailto:a@b.com>>' reads
    as 'Name <a@b.com>'."""
    return _CID_RE.sub("", _MAILTO_RE.sub("", body))


def build_email_text(msg, max_chars=20000, internal_domains=()):
    """Header + body for the AI. The 'Sender type' line is decided here by domain,
    not by the AI: INTERNAL = firm/affiliate staff wrote or forwarded it,
    EXTERNAL = a third party (the partner) wrote to the alias directly."""
    name = (msg.get("from_name") or "").strip()
    from_line = f"{name} <{msg['from']}>" if name else msg["from"]
    kind = ""
    if internal_domains:
        label = "INTERNAL" if is_internal(msg["from"], internal_domains) else "EXTERNAL"
        kind = f"Sender type: {label}\n"
    names = msg.get("names") or {}
    header = (
        f"From: {from_line}\n{kind}To: {_with_names(msg['to'], names)}\n"
        f"Cc: {_with_names(msg['cc'], names)}\nDate: {msg['received']}\n"
        f"Subject: {msg['subject']}\n\n"
    )
    return (header + strip_mail_clutter(msg.get("body") or ""))[:max_chars]


def outcome_for(cfg, stages):
    """Outcome of an Incoming referral from the stages of its linked Deals, or None when
    it has no Deals (then the Outcome is left as it is).

    The outcome is only decided once EVERY linked Deal is closed:
      - any Deal still in play                 -> Open
      - all Deals won                          -> Converted
      - all Deals lost                         -> Lost
      - all closed, some won and some lost     -> MIXED_DEAL_OUTCOME (default Converted)
    """
    stages = [(s or "").strip().lower() for s in stages]
    if not stages:
        return None
    won = {s.strip().lower() for s in cfg.won_stages}
    lost = {s.strip().lower() for s in cfg.lost_stages}
    if any(s not in won and s not in lost for s in stages):
        return cfg.outcome_values["open"]
    if all(s in won for s in stages):
        return cfg.outcome_values["won"]
    if all(s in lost for s in stages):
        return cfg.outcome_values["lost"]
    return cfg.outcome_values.get(cfg.mixed_outcome, cfg.outcome_values["won"])