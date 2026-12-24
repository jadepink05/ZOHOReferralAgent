"""Show what `python run.py poll` would read from the referral mailbox. Writes nothing and
does not call the AI.

    python tools/peek_mailbox.py              # last 120 minutes
    python tools/peek_mailbox.py --minutes 30

Use it when a poll says "no referral found": it lists every message in the Inbox that the
poll sees (sender, recipients, subject, start of the body). A bounce notice
("Undeliverable"), an out-of-office or a mail that is not in the Inbox shows up here."""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from referral_agent.config import Config
from referral_agent.envfile import load_env_file
from referral_agent.graph import Graph


def main(argv=None, cfg=None, graph=None, out=print):
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=int, default=120)
    args = ap.parse_args(argv)
    if graph is None:
        load_env_file()
        cfg = cfg or Config.from_env()
        missing = [n for n in ("graph_tenant_id", "graph_client_id", "graph_client_secret", "mailbox")
                   if not getattr(cfg, n)]
        if missing:
            out("Missing settings: " + ", ".join(missing))
            return 1
        graph = Graph(cfg)
    count = 0
    for m in graph.recent_messages(args.minutes):
        count += 1
        body = " ".join((m["body"] or "").split())[:160]
        out(f"\n{m['received']}  Message {count}")
        out(f"  From:    {m['from_name']} <{m['from']}>")
        out(f"  To:      {', '.join(m['to'])}")
        out(f"  Cc:      {', '.join(m['cc'])}")
        out(f"  Subject: {m['subject']}")
        out(f"  Body:    {body}")
    out(f"\n{count} message(s) in the Inbox in the last {args.minutes} minutes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())