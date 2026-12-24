"""Check the Zoho connection on your own PC. Reads only.

    python tools/check_zoho.py                       field API names, types and lookup targets
    python tools/check_zoho.py --email a@b.com       also look up a Contact and its Deals

For every field the code writes it prints the API name, the Zoho field type and, for
lookups, the module it points to, and flags anything that does not match what the code
expects. A mismatch means the field is a different kind than the code assumes: fix the
API name in .env (ZOHO_FIELD_<KEY>) or the field in Zoho.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from referral_agent.config import Config
from referral_agent.envfile import load_env_file
from referral_agent.zoho import Zoho

USER = {"userlookup", "ownerlookup"}
MULTI_USER = USER | {"multiuserlookup"}
# key -> (accepted Zoho data types, lookup target module or None, meaning)
EXPECTED = {
    "partner_account": ({"lookup"}, "Accounts", "partner organisation"),
    "client_account": ({"lookup"}, "Accounts", "client organisation"),
    "partner_contact": ({"lookup"}, "Contacts", "partner person"),
    "client_contact": ({"lookup"}, "Contacts", "client person"),
    "owner": (MULTI_USER, None, "firm relationship owners (multi-user)"),
    "partner_user": (USER, None, "firm partner owner (From person)"),
    "record_owner": (USER, None, "standard record owner"),
    "deal": ({"multiselectlookup"}, None, "related Deals"),
    "partner_contact_u": ({"text"}, None, "partner person, unmatched"),
    "client_contact_u": ({"text"}, None, "client person, unmatched"),
    "partner_email_u": ({"email"}, None, "partner email, unmatched"),
    "client_email_u": ({"email"}, None, "client email, unmatched"),
    "partner_org_u": ({"text"}, None, "partner organisation, unmatched"),
    "client_org_u": ({"text"}, None, "client organisation, unmatched"),
    "date": ({"date"}, None, "referral date"),
    "tracker_marked": ({"boolean"}, None, "deal tracker was marked (optional)"),
    "practice_areas": ({"text", "textarea", "picklist", "multiselectpicklist"}, None,
                       "practice areas copied from the Deal"),
}
PARTNER_KEYS = {"name", "account", "email_u", "org_u", "referrals", "owner", "practice_areas",
                "total_referrals", "total_deals", "converted_deals", "won_deal_value",
                "last_referral_date", "deals_summary"}


def _target(field):
    look = field.get("lookup") or {}
    return ((look.get("module") or {}).get("api_name")) or None


def check_module(zoho, module, configured, keys, env_prefix, expected=None, show_all=True):
    out = zoho._request("GET", "settings/fields", params={"module": module})
    fields = {f["api_name"]: f for f in out.get("fields", [])}
    if show_all:
        print(f"\nModule {module}: {len(fields)} fields. Label -> API name (type)")
        for api, f in fields.items():
            print(f"  {f['field_label']:<38} {api:<34} {f.get('data_type', '')}")
    print(f"\nFields the code uses in {module}:")
    ok = True
    for key in sorted(keys):
        api = configured.get(key)
        if not api:
            print(f"  {key:<20} (switched off)")
            continue
        f = fields.get(api)
        if f is None:
            ok = False
            print(f"  {key:<20} {api:<34} NOT FOUND - set {env_prefix}{key.upper()}")
            continue
        notes = []
        if expected and key in expected:
            types, target, meaning = expected[key]
            if f.get("data_type") not in types:
                notes.append(f"CHECK type is {f.get('data_type')}, code expects {'/'.join(sorted(types))}")
            if target and _target(f) and _target(f) != target:
                notes.append(f"CHECK points to {_target(f)}, code expects {target}")
        print(f"  {key:<20} {api:<34} {'OK' if not notes else '; '.join(notes)}")
        ok &= not notes
    return ok


def check_outcome_values(zoho, cfg):
    """The Outcome dropdown must hold the words the agent writes. Skipped when Zoho does
    not return the dropdown values."""
    api = cfg.fields.get("outcome")
    if not api:
        return True
    fields = zoho._request("GET", "settings/fields",
                           params={"module": cfg.referrals_module}).get("fields", [])
    f = next((x for x in fields if x.get("api_name") == api), None) or {}
    have = {v.get("display_value") or v.get("actual_value")
            for v in f.get("pick_list_values") or []}
    if not have:
        return True
    names = {"open": "OUTCOME_OPEN", "won": "OUTCOME_CONVERTED", "lost": "OUTCOME_LOST",
             "not_tracked": "OUTCOME_NOT_TRACKED"}
    print(f"\nReferral Outcome dropdown holds: {sorted(have)}")
    ok = True
    for key, value in cfg.outcome_values.items():
        found = value in have
        ok &= found
        print(f"  {key:<12} {value!r:<18} "
              f"{'OK' if found else 'NOT FOUND - add it to the dropdown or set ' + names[key]}")
    return ok


def main(argv=None, cfg=None, zoho=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", help="look up this Contact by exact email")
    args = ap.parse_args(argv)
    if cfg is None:
        load_env_file()
        cfg = Config.from_env()
        cfg.validate(for_job="retry")
    zoho = zoho or Zoho(cfg)

    ok = check_module(zoho, cfg.referrals_module, cfg.fields, set(cfg.fields),
                      "ZOHO_FIELD_", EXPECTED)
    ok &= check_outcome_values(zoho, cfg)
    ok &= check_module(zoho, "Deals", {"practice_areas": cfg.deal_fields.get("practice_areas")},
                       {"practice_areas"}, "ZOHO_DEAL_FIELD_")
    for api in [a.strip() for a in (cfg.deal_fields.get("owners") or "").split(",") if a.strip()]:
        print(f"\nDeal owner field {api} (should be a user / multi-user field):")
        ok &= check_module(zoho, "Deals", {"owners": api}, {"owners"}, "ZOHO_DEAL_FIELD_",
                           {"owners": (MULTI_USER, None, "Deal owner(s)")}, show_all=False)
    ok &= check_module(zoho, cfg.referring_partners_module, cfg.partner_fields,
                       PARTNER_KEYS, "ZOHO_PARTNER_FIELD_")

    if args.email:
        c = zoho.find_contact_by_email(args.email)
        print(f"\nContact {args.email}:", c and {"id": c["id"], "account": (c.get("Account_Name") or {}).get("name")} or "no single match")
        if c:
            for d in zoho.deals_for_contact(c["id"]):
                owner = d.get("Owner") or {}
                print("  Deal", d["id"], d.get("Deal_Name"), d.get("Created_Time"),
                      d.get("Stage"), "| owner id:", owner.get("id"), "name:", owner.get("name"),
                      "| already linked to a referral:", zoho.deal_is_linked(d["id"]))
    print("\nEvery field exists with the expected type." if ok
          else "\nFix the NOT FOUND / CHECK lines above before saving records.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())