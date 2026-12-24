"""Run one sample email through the real AI and real Zoho, with no mailbox needed.

    python tools/try_email.py sample.txt --from priya@firm.example
        dry run: prints what the AI extracted and the record it WOULD save
    python tools/try_email.py sample.txt --from priya@firm.example --save
        also writes the Referral to Zoho (run twice to see the duplicate check)

sample.txt holds the email text as it would appear in the mailbox, including any
forwarded part. Use made-up or already-approved data only."""
import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from referral_agent import ai
from referral_agent.config import Config
from referral_agent.envfile import load_env_file
from referral_agent.processor import Processor
from referral_agent.zoho import Zoho


def build_message(args, body):
    return {
        "id": "local-test",
        "internet_message_id": f"<test-{uuid.uuid4().hex}@local>",   # new every run
        "conversation_id": args.conversation,
        "subject": args.subject,
        "from": args.sender,
        "from_name": args.sender_name or "",
        "to": [args.to],
        "cc": list(args.cc),
        "received": args.received or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "body": body,
    }


def main(argv=None, cfg=None, zoho=None, extract=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--from", dest="sender", required=True,
                    help="From address. A firm/affiliate address = staff forwarding or writing; "
                         "any other address = the partner writing directly")
    ap.add_argument("--from-name", dest="sender_name", default="", help="From display name (optional)")
    ap.add_argument("--to", default="referral@firm.example",
                    help="To address; add more with --cc to test the owner fallback")
    ap.add_argument("--cc", action="append", default=[], help="Cc address (repeatable)")
    ap.add_argument("--subject", default="Referral")
    ap.add_argument("--conversation", default="local-test-conversation")
    ap.add_argument("--received", help="e.g. 2026-12-01T09:30:00Z (default: now)")
    ap.add_argument("--save", action="store_true", help="actually write to Zoho")
    args = ap.parse_args(argv)

    if cfg is None:
        load_env_file()
        cfg = Config.from_env()
        cfg.validate(for_job="ai")
    zoho = zoho or Zoho(cfg)
    base_extract = extract or (lambda text: ai.extract(text, cfg))

    def show_extract(text):
        data = base_extract(text)
        print("\n--- AI extraction ---")
        print(json.dumps(data, indent=2))
        return data

    if not args.save:
        def dry_upsert(fields):
            print("\n--- Record that would be saved (dry run, nothing written) ---")
            print(json.dumps(fields, indent=2, default=str))
            return {"id": "DRY-RUN", "action": "none"}

        def dry_create_partner(fields):
            print("\n--- Referring Partner that would be created (dry run) ---")
            print(json.dumps(fields, indent=2, default=str))
            return {"id": "DRY-RUN-PARTNER", "action": "dry-run"}

        def dry_update_partner(record_id, fields):
            print("\n--- Referring Partner update that would be made (dry run) ---")
            print(json.dumps({"id": record_id, **fields}, indent=2, default=str))

        def dry_link_partner(partner_id, referral_id):
            print("\n--- Referring Partner link that would be made (dry run) ---")
            print(json.dumps({"partner_id": partner_id, "referral_id": referral_id}, indent=2))
            return True

        zoho.upsert_referral = dry_upsert
        zoho.create_referring_partner = dry_create_partner
        zoho.update_referring_partner = dry_update_partner
        zoho.link_referring_partner_to_referral = dry_link_partner

    with open(args.file, encoding="utf-8") as fh:
        body = fh.read()
    results = Processor(cfg, zoho, show_extract).process_message(build_message(args, body))
    print("\n--- Result ---")
    for r in results:
        print(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
