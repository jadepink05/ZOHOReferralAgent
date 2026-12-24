"""Find which part of the retry's Zoho query is rejected. Read-only: runs small
SELECT queries against Referrals and prints OK or the Zoho error for each."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from referral_agent.config import Config
from referral_agent.envfile import load_env_file
from referral_agent.zoho import Zoho, ZohoError

load_env_file()
cfg = Config.from_env()
z = Zoho(cfg)
M, F = cfg.referrals_module, cfg.fields


def run(label, query):
    try:
        rows = z.coql(query)
        print(f"OK     {label}  ({len(rows)} rows)")
    except ZohoError as exc:
        msg = str(exc).split("-> ", 1)[-1][:160]
        print(f"FAIL   {label}\n         {msg}")


print("--- baseline")
run("select id", f"select id from {M} where id is not null limit 2")

print("--- each column the retry selects")
keys = ["direction", "date", "partner_account", "client_account", "partner_contact",
        "client_contact", "deal", "partner_email_u", "client_email_u", "partner_org_u",
        "client_org_u", "client_contact_u", "partner_contact_u", "outcome", "owner",
        "partner_user", "record_owner", "tracker_marked", "practice_areas"]
for k in keys:
    if F.get(k):
        run(f"select {F[k]}  [{k}]", f"select id, {F[k]} from {M} where id is not null limit 2")

print("--- each condition the retry uses")
since = "2026-01-01"
for k in ("partner_contact", "client_contact", "partner_account", "client_account", "deal"):
    run(f"{F[k]} is null  [{k}]", f"select id from {M} where {F[k]} is null limit 2")
run(f"{F['outcome']} = 'Open'", f"select id from {M} where {F['outcome']} = 'Open' limit 2")
run(f"{F['date']} >= '{since}'", f"select id from {M} where {F['date']} >= '{since}' limit 2")

print("--- combined shapes")
a, b = F["partner_contact"], F["client_contact"]
run("two conditions, double brackets",
    f"select id from {M} where (({a} is null) or ({b} is null)) limit 2")
run("two conditions, no brackets",
    f"select id from {M} where {a} is null or {b} is null limit 2")
run("and + date",
    f"select id from {M} where (({F['outcome']} = 'Open') and ({F['date']} >= '{since}')) limit 2")