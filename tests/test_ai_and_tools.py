import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

from referral_agent import ai
from referral_agent.config import Config
from referral_agent.envfile import load_env_file
from test_agent import BODY, FakeZoho, item

import check_zoho
import try_email

REFERRALS = {"referrals": [{"direction": "Incoming", "partner_name": "Rahul", "partner_email": None,
                            "partner_organisation": None, "client_name": "Meera",
                            "client_email": None, "client_organisation": None}]}


class Resp:
    status_code, headers = 200, {}
    def __init__(self, payload): self._p = payload
    def raise_for_status(self): pass
    def json(self): return self._p


class Http:
    def __init__(self, payload): self.payload, self.calls = payload, []
    def post(self, url, **kw):
        self.calls.append((url, kw)); return Resp(self.payload)


def openai_reply(content=None, refusal=None):
    return {"choices": [{"message": {"content": content, "refusal": refusal}}]}


class AiProviderTests(unittest.TestCase):
    def test_openai_direct_request_shape(self):
        cfg = Config(ai_provider="openai", openai_api_key="k", openai_model="my-model")
        http = Http(openai_reply(json.dumps(REFERRALS)))
        self.assertEqual(ai.extract("email text", cfg, http)["referrals"][0]["client_name"], "Meera")
        url, kw = http.calls[0]
        self.assertEqual(url, "https://api.openai.com/v1/chat/completions")
        self.assertEqual(kw["headers"]["Authorization"], "Bearer k")
        body = kw["json"]
        self.assertEqual(body["model"], "my-model")
        self.assertTrue(body["response_format"]["json_schema"]["strict"])
        self.assertNotIn("temperature", body)
        self.assertEqual(body["messages"][1]["content"], "email text")

    def test_azure_request_shape(self):
        cfg = Config(ai_provider="azure", azure_endpoint="https://r.openai.azure.com",
                     azure_deployment="dep1", azure_api_version="2099-01-01", azure_api_key="az")
        http = Http(openai_reply(json.dumps(REFERRALS)))
        ai.extract("x", cfg, http)
        url, kw = http.calls[0]
        self.assertEqual(url, "https://r.openai.azure.com/openai/deployments/dep1/chat/completions?api-version=2099-01-01")
        self.assertEqual(kw["headers"]["api-key"], "az")
        self.assertNotIn("model", kw["json"])

    def test_gemini_still_works(self):
        cfg = Config(ai_provider="gemini", gemini_api_key="g")
        payload = {"candidates": [{"content": {"parts": [{"text": json.dumps(REFERRALS)}]}}]}
        http = Http(payload)
        self.assertEqual(len(ai.extract("x", cfg, http)["referrals"]), 1)
        self.assertEqual(http.calls[0][1]["headers"]["x-goog-api-key"], "g")

    def test_refusal_and_bad_output_raise(self):
        cfg = Config(ai_provider="openai", openai_api_key="k", openai_model="m")
        with self.assertRaises(ValueError):
            ai.extract("x", cfg, Http(openai_reply(None, "no")))
        with self.assertRaises(ValueError):
            ai.extract("x", cfg, Http(openai_reply(json.dumps({"other": 1}))))

    def test_strict_schema_rules(self):
        schema = ai._openai_schema()
        inner = schema["properties"]["referrals"]["items"]
        self.assertEqual(set(inner["required"]), set(inner["properties"]))
        self.assertIs(inner["additionalProperties"], False)
        self.assertIs(schema["additionalProperties"], False)

    def test_provider_validation(self):
        with self.assertRaises(RuntimeError):
            Config(ai_provider="nope").ai_settings_needed()
        cfg = Config(zoho_client_id="a", zoho_client_secret="b", zoho_refresh_token="c",
                     ai_provider="openai")
        with self.assertRaises(RuntimeError) as cm:
            cfg.validate(for_job="ai")
        self.assertIn("openai_model", str(cm.exception))
        cfg.openai_api_key, cfg.openai_model = "k", "m"
        cfg.validate(for_job="ai")


class RetryHttpTests(unittest.TestCase):
    class R:
        def __init__(self, status, headers=None): self.status_code, self.headers = status, headers or {}
        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")
        def json(self): return {}

    def setUp(self):
        from referral_agent import httpretry
        self.h = httpretry
        self.waits = []
        self._orig = httpretry.time.sleep
        httpretry.time.sleep = self.waits.append

    def tearDown(self):
        self.h.time.sleep = self._orig

    def run_with(self, statuses, headers=None):
        it = iter(statuses)
        calls = []
        def send():
            calls.append(1)
            return self.R(next(it), headers)
        return self.h.call(send), len(calls)

    def test_retries_busy_then_succeeds(self):
        r, n = self.run_with([503, 503, 200])
        self.assertEqual((r.status_code, n, self.waits), (200, 3, [1, 2]))

    def test_gives_up_after_three_attempts(self):
        r, n = self.run_with([503, 503, 503])
        self.assertEqual((r.status_code, n), (503, 3))
        with self.assertRaises(RuntimeError):
            r.raise_for_status()

    def test_client_errors_are_not_retried(self):
        r, n = self.run_with([400])
        self.assertEqual((r.status_code, n, self.waits), (400, 1, []))

    def test_retry_after_header_is_used_but_capped(self):
        self.run_with([429, 200], headers={"Retry-After": "120"})
        self.assertEqual(self.waits, [30])

    def test_ai_call_retries_through_the_helper(self):
        class H:
            def __init__(self): self.n = 0
            def post(self, url, **kw):
                self.n += 1
                status = 503 if self.n == 1 else 200
                r = RetryHttpTests.R(status)
                r.json = lambda: {"candidates": [{"content": {"parts": [{"text": json.dumps(REFERRALS)}]}}]}
                return r
        http = H()
        out = ai.extract("email", Config(ai_provider="gemini", gemini_api_key="k"), http)
        self.assertEqual(http.n, 2)
        self.assertEqual(len(out["referrals"]), 1)


class PeekMailboxTests(unittest.TestCase):
    def test_lists_messages_without_calling_the_ai(self):
        import peek_mailbox
        class G:
            def recent_messages(self, minutes):
                assert minutes == 30
                yield {"received": "2026-12-10T10:00:00Z", "from": "postmaster@x.com",
                       "from_name": "Postmaster", "to": ["me@x.com"], "cc": [],
                       "subject": "Undeliverable: Hi", "body": "Your message  wasn't\ndelivered"}
        lines = []
        code = peek_mailbox.main(["--minutes", "30"], graph=G(), out=lines.append)
        text = "\n".join(lines)
        self.assertEqual(code, 0)
        self.assertIn("Undeliverable: Hi", text)
        self.assertIn("Your message wasn't delivered", text)     # whitespace collapsed
        self.assertIn("1 message(s)", text)

    def test_missing_settings_are_reported(self):
        import peek_mailbox
        lines = []
        code = peek_mailbox.main([], cfg=Config(), out=lines.append)
        self.assertEqual(code, 1)
        self.assertIn("graph_tenant_id", lines[0])


class PromptTests(unittest.TestCase):
    def test_prompt_covers_partner_named_in_a_forwarding_note(self):
        self.assertIn("referral to be paid", ai.SYSTEM_PROMPT)
        self.assertIn("Cc of the forwarded trail", ai.SYSTEM_PROMPT)

    def test_prompt_covers_staff_conversation_with_the_alias_copied(self):
        self.assertIn("alias only copied", " ".join(ai.SYSTEM_PROMPT.split()))


class EnvFileTests(unittest.TestCase):
    def test_loads_values_and_keeps_existing(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, ".env")
            open(path, "w").write('# c\nREF_TEST_A="one"\nREF_TEST_B=two\n\nbad line\n')
            os.environ["REF_TEST_B"] = "already"
            try:
                self.assertTrue(load_env_file(path))
                self.assertEqual(os.environ["REF_TEST_A"], "one")
                self.assertEqual(os.environ["REF_TEST_B"], "already")
            finally:
                os.environ.pop("REF_TEST_A", None); os.environ.pop("REF_TEST_B", None)
            self.assertFalse(load_env_file(os.path.join(d, "missing.env")))


class ToolTests(unittest.TestCase):
    @staticmethod
    def _metadata(cfg, drop=(), wrong_type=()):
        """Zoho field metadata that matches what the code expects."""
        def fields_for(module):
            out = []
            if module == cfg.referrals_module:
                for key, api in cfg.fields.items():
                    if not api or api in drop:
                        continue
                    f = {"field_label": api, "api_name": api, "data_type": "text"}
                    if key in check_zoho.EXPECTED:
                        types, target, _ = check_zoho.EXPECTED[key]
                        f["data_type"] = sorted(types)[0]
                        if target:
                            f["lookup"] = {"module": {"api_name": target}}
                    if key in wrong_type:
                        f["data_type"], f.pop("lookup", None)
                        f["data_type"] = "text"
                    out.append(f)
            elif module == "Deals":
                out = [{"field_label": "Practice", "api_name": cfg.deal_fields["practice_areas"],
                        "data_type": "multiselectpicklist"}]
                out += [{"field_label": a, "api_name": a.strip(), "data_type": "multiuserlookup"}
                        for a in cfg.deal_fields["owners"].split(",")]
            else:
                out = [{"field_label": v, "api_name": v, "data_type": "text"}
                       for v in cfg.partner_fields.values() if v]
            return out
        return fields_for

    def _zoho_with(self, meta):
        class Z(FakeZoho):
            def _request(self, method, path, **kw):
                return {"fields": meta(kw["params"]["module"])}
        return Z()

    def test_check_zoho_reports_missing_field_names(self):
        cfg = Config()
        z = self._zoho_with(self._metadata(cfg, drop=("Referral_Source_Key",)))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = check_zoho.main([], cfg=cfg, zoho=z)
        self.assertEqual(code, 1)
        self.assertIn("NOT FOUND - set ZOHO_FIELD_SOURCE_KEY", buf.getvalue())

    def test_check_zoho_all_good(self):
        cfg = Config()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = check_zoho.main([], cfg=cfg, zoho=self._zoho_with(self._metadata(cfg)))
        self.assertEqual(code, 0, buf.getvalue())

    def test_check_zoho_flags_wrong_field_type_and_lookup_target(self):
        cfg = Config()
        z = self._zoho_with(self._metadata(cfg, wrong_type=("partner_account",)))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = check_zoho.main([], cfg=cfg, zoho=z)
        self.assertEqual(code, 1)
        self.assertIn("CHECK type is text, code expects lookup", buf.getvalue())

    def test_check_zoho_flags_lookup_pointing_at_wrong_module(self):
        cfg = Config()
        meta = self._metadata(cfg)
        def tweaked(module):
            fields = meta(module)
            for f in fields:
                if f["api_name"] == cfg.fields["client_contact"]:
                    f["lookup"] = {"module": {"api_name": "Accounts"}}
            return fields
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = check_zoho.main([], cfg=cfg, zoho=self._zoho_with(tweaked))
        self.assertEqual(code, 1)
        self.assertIn("points to Accounts, code expects Contacts", buf.getvalue())

    def _run_try(self, extra):
        z, cfg = FakeZoho(), Config()
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "s.txt"); open(f, "w").write(BODY)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                try_email.main([f, "--from", "priya@firm.example"] + extra, cfg=cfg, zoho=z,
                               extract=lambda text: {"referrals": [item()]})
        return z, buf.getvalue()

    def test_try_email_dry_run_writes_nothing(self):
        z, out = self._run_try([])
        self.assertEqual(z.saved, [])
        self.assertIn("would be saved", out)
        self.assertIn("DRY-RUN", out)

    def test_try_email_save_writes_once(self):
        z, out = self._run_try(["--save"])
        self.assertEqual(len(z.saved), 1)
        self.assertNotIn("would be saved", out)


if __name__ == "__main__":
    unittest.main()


class GraphNamesTests(unittest.TestCase):
    def test_display_names_are_kept_for_from_to_and_cc(self):
        from referral_agent.graph import Graph
        m = {"id": "1", "from": {"emailAddress": {"address": "A@x.com", "name": "Asha"}},
             "toRecipients": [{"emailAddress": {"address": "p@y.com", "name": "Partner P"}}],
             "ccRecipients": [{"emailAddress": {"address": "c@z.com", "name": "c@z.com"}}]}
        self.assertEqual(Graph._names(m), {"a@x.com": "Asha", "p@y.com": "Partner P"})