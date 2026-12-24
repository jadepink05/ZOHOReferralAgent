"""Run sample referral emails through the configured AI provider.

Usage from the project folder, with its virtual environment active:
    python tools/run_gemini_cases.py

This script only calls the AI extraction function. It does not connect to Zoho,
Microsoft Graph, or write any CRM records.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from referral_agent import ai
from referral_agent.config import Config
from referral_agent.envfile import load_env_file


CASES = [
    (
        "0. Naman's incoming referral to Asha",
        """From: Naman Bhansali <naman.bhansali@mitwpu.edu.in>
To: Asha Rao <asha.rao@firm.example>
Subject: Incoming referral: Rohan Patil

Hi Asha,

I would like to refer a client, Rohan Patil, to the firm. Rohan is the
Operations Director at Sample Client Pvt Ltd and needs help reviewing a
commercial services agreement. You can reach him at
rohan.patil@sample-client.example.

Regards,
Naman Bhansali
MIT-WPU""",
    ),
    (
        "1. Incoming referral with complete details",
        """From: Ananya Rao <ananya@northstarlegal.com>
Subject: Referral - Arjun Mehta

Hello team,
I am referring our client Arjun Mehta (arjun.mehta@brighttech.example), CFO at
BrightTech India Pvt Ltd. He needs advice on a commercial contract.
Regards,
Ananya Rao
Northstar Legal""",
    ),
    (
        "2. Incoming referral forwarded by internal staff",
        """From: Priya <priya@firm.example>
Subject: Fwd: Introduction

Forwarding this for your review.

---------- Forwarded message ----------
From: Daniel Kim <daniel@harborpartners.example>
Subject: Client introduction

Please meet our client Sofia Chen, founder of Cedar Labs. She can be reached
at sofia@cedarlabs.example. She needs help with an employment matter.

Regards,
Daniel Kim
Harbor Partners""",
    ),
    (
        "3. Incoming email referring two clients",
        """From: Elena <elena@ridgeway.example>
Subject: Two client referrals

Hello,
I would like to refer two clients to your team: Maya Singh (maya@orbit.example)
of Orbit Retail, and Kabir Das (kabir@northwind.example) of Northwind Foods.
Both need help reviewing supplier agreements.

Thanks,
Elena
Ridgeway Advisory""",
    ),
    (
        "4. Outgoing introduction to an external partner",
        """From: Priya <priya@firm.example>
To: Marcus <marcus@finchlaw.example>
Subject: Introduction: our client

Hi Marcus,
I would like to introduce our client Tara Iyer (tara@solstice.example) of
Solstice Energy. She is looking for tax advice, and I thought your team at
Finch Law could assist.

Best,
Priya""",
    ),
    (
        "5. Message that is not clearly a referral",
        """From: Alex <alex@somefirm.example>
Subject: Meeting next week

Hi,
Are you available next week to discuss the matter? I can share more details
after we speak.

Thanks,
Alex""",
    ),
]


def main():
    load_env_file()
    cfg = Config.from_env()
    cfg.validate(for_job="ai")

    failures = 0
    for title, email_text in CASES:
        print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")
        try:
            result = ai.extract(email_text, cfg)
            print(json.dumps(result, indent=2, ensure_ascii=False))
        except Exception as exc:
            failures += 1
            print(f"ERROR: {type(exc).__name__}: {exc}")

    print(f"\nFinished: {len(CASES) - failures}/{len(CASES)} cases returned results.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
