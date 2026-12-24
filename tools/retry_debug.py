import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from datetime import date, timedelta

from referral_agent.config import Config
from referral_agent.envfile import load_env_file
from referral_agent.zoho import Zoho

load_env_file()
cfg = Config.from_env()
z = Zoho(cfg)
F = cfg.fields
since = (date.today() - timedelta(days=cfg.deal_days_after)).isoformat()
rows = z.referrals_needing_links(since)
print("rows returned:", len(rows), " since:", since)
for r in rows:
    print("-" * 60)
    print("id", r["id"])
    for k in ("date", "outcome", "client_contact", "client_account", "client_contact_u",
              "client_email_u", "client_org_u", "partner_contact", "partner_account",
              "partner_email_u", "partner_org_u"):
        if F.get(k):
            print(f"  {k:18} {F[k]:32} = {r.get(F[k])!r}")
    for side in ("client", "partner"):
        e = r.get(F[f"{side}_email_u"]) if F.get(f"{side}_email_u") else None
        if e:
            c = z.find_contact_by_email(e)
            print(f"  {side}: Contact with email {e!r} ->", c and c["id"])
        o = r.get(F[f"{side}_org_u"]) if F.get(f"{side}_org_u") else None
        if o:
            a = z.find_account_by_name(o)
            print(f"  {side}: Account named {o!r} ->", a and a["id"])
