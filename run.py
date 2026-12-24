"""Entry point for the container.

    python run.py poll    read the alias mailbox and create Referral records
    python run.py retry   link Contacts and Deals that appeared later, then refresh
                          every Referring Partner's summary fields
    python run.py stats   refresh Referral outcomes from their Deals, then the
                          Referring Partner summary fields

Run `poll` every 5 minutes and `retry` once a day (Container Apps Jobs, cron).
Exit code 1 means something failed, so the job shows as Failed in Azure."""
import logging
import sys

from referral_agent import ai
from referral_agent.config import Config
from referral_agent.envfile import load_env_file
from referral_agent.graph import Graph
from referral_agent.partnerstats import refresh_all_partners
from referral_agent.processor import Processor
from referral_agent.retry import refresh_outcomes, run_retry
from referral_agent.zoho import Zoho

log = logging.getLogger("referral_agent")


def poll_once(graph, processor):
    """Process every recent message. Returns the number of failed messages."""
    failures = 0
    for msg in graph.recent_messages():
        try:
            for result in processor.process_message(msg):
                log.info("%s -> %s", msg["internet_message_id"], result)
                if result.get("status") == "failed":
                    failures += 1
        except Exception:
            failures += 1
            log.exception("Message failed: %s", msg["internet_message_id"])
    return failures


def main(argv):
    if len(argv) != 2 or argv[1] not in ("poll", "retry", "stats"):
        print(__doc__)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_env_file()
    cfg = Config.from_env()
    cfg.validate(for_job=argv[1])
    zoho = Zoho(cfg)
    if argv[1] == "retry":
        run_retry(cfg, zoho)
        return 0
    if argv[1] == "stats":
        log.info("Outcome refresh: %s referrals changed", refresh_outcomes(zoho, cfg))
        _, failed = refresh_all_partners(zoho, cfg)
        return 1 if failed else 0
    processor = Processor(cfg, zoho, lambda text: ai.extract(text, cfg))
    return 1 if poll_once(Graph(cfg), processor) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))