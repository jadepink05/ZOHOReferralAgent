import unittest
from datetime import date

from referral_agent import logic
from referral_agent.config import Config
from referral_agent.processor import Processor
from referral_agent.retry import refresh_outcomes, run_retry
from referral_agent.zoho import Zoho
import run

CFG = Config()
CFG.deal_fields["practice_areas"] = "Practice_Areas"      # off by default until Deals has it
F = CFG.fields


class FakeZoho:
    def __init__(self):
        self.contacts = {}        # email -> contact dict
        self.accounts = {}        # exact account name -> {"id", "Account_Name"}
        self.deals = {}           # contact id -> list of deals
        self.account_deals = {}   # account id -> list of deals
        self.name_deals = {}      # name term -> list of deals
        self.user_names = {}      # full name -> user id
        self.linked = set()
        self.users = {}
        self.saved = []
        self.seen_msgs = set()
        self.keys = set()
        self.recent = {}          # base key -> referral id, for referrals inside the window
        self.recent_since = []    # the `since` dates the agent asked for
        self.to_retry = []
        self.updates = []
        self.partners = []        # referring partner records
        self.created_partners = []
        self.partner_links = []   # (partner id, referral id)
        self.fail_partner = False
        self.p_referrals = {}     # partner id -> referral ids
        self.r_dates = {}         # referral id -> date
        self.r_deals = {}         # referral id -> deal ids
        self.deal_rows = {}       # deal id -> {"id", "Deal_Name", "Stage", "Amount"}
        self.fail_stats = False
        self.by_outcome = {}      # outcome value -> list of {"id", Outcome} rows
        self.r_owners = {}        # referral id -> owner entries as Zoho returns them
        self.client_recent = {}   # client Contact id or email -> referral id

    def partner_referral_ids(self, pid):
        if self.fail_stats:
            raise RuntimeError("stats down")
        return list(self.p_referrals.get(pid, []))
    def referral_dates(self, ids): return [self.r_dates[i] for i in ids if i in self.r_dates]
    def deal_ids_for_referrals(self, ids):
        return list(dict.fromkeys(d for i in ids for d in self.r_deals.get(i, [])))
    def deals_by_ids(self, ids): return [self.deal_rows[i] for i in ids]
    def all_referring_partner_ids(self): return list(self.p_referrals)
    def referrals_by_outcome(self, value): return list(self.by_outcome.get(value, []))
    def referral_owners(self, rid): return list(self.r_owners.get(rid, []))

    def referral_exists_for_message(self, mid): return mid in self.seen_msgs
    def find_referral_by_key(self, key): return {"id": "x"} if key in self.keys else None
    def find_recent_referral(self, base, since):
        self.recent_since.append(since)
        return {"id": self.recent[base]} if base in self.recent else None
    def find_recent_referral_for_client(self, contact_id, email, since):
        self.recent_since.append(since)
        for k in (contact_id, email):
            if k and k in self.client_recent:
                return {"id": self.client_recent[k]}
        return None
    def find_contact_by_email(self, e): return self.contacts.get(e)
    def find_account_by_name(self, name): return self.accounts.get(name)
    def deals_for_contact(self, cid): return self.deals.get(cid, [])
    def deals_for_account(self, aid): return self.account_deals.get(aid, [])
    def deals_by_name(self, term): return self.name_deals.get(term, [])
    def find_user_id_by_name(self, n): return self.user_names.get(n)
    def deal_is_linked(self, did): return did in self.linked
    def find_user_id(self, e): return self.users.get(e)
    def upsert_referral(self, fields):
        self.saved.append(fields)
        return {"id": "r1", "action": "insert"}
    def referrals_needing_links(self, since=None): return self.to_retry
    def update_referral(self, rid, fields): self.updates.append((rid, fields))
    def find_referring_partner(self, account_id=None, email=None, name=None):
        return self.partners[0] if self.partners else None
    def create_referring_partner(self, fields):
        if self.fail_partner:
            raise RuntimeError("partner module down")
        rec = {"id": f"p{len(self.partners) + 1}", **fields}
        self.partners.append(rec)
        self.created_partners.append(fields)
        return {"id": rec["id"], "action": "insert"}
    def update_referring_partner(self, rid, fields): self.updates.append((rid, fields))
    def link_referring_partner_to_referral(self, pid, rid):
        self.partner_links.append((pid, rid))
        return True


def msg(body, sender="priya@firm.example", received="2026-11-20T05:00:00Z"):
    return {
        "id": "m1", "internet_message_id": "<abc@x>", "conversation_id": "conv1",
        "subject": "Referral", "from": sender, "to": ["referral@firm.example"],
        "cc": [], "received": received, "body": body,
    }


BODY = "Referred by Rahul Sharma (rahul@abclegal.com), ABC Legal. Client Meera Shah meera@xyz.com of XYZ Pvt Ltd."


def owners_ok(tc, f, ids):
    """Referral owners is a list; the single-user fields hold the first owner."""
    tc.assertEqual(f[F["owner"]], [{F["owner"]: {"id": i}} for i in ids])
    for k in ("partner_user", "record_owner"):
        if F[k]:
            tc.assertEqual(f[F[k]], {"id": ids[0]})


def item(**kw):
    base = dict(direction="Incoming", partner_name="Rahul Sharma",
                partner_email="rahul@abclegal.com", partner_organisation="ABC Legal",
                client_name="Meera Shah", client_email="meera@xyz.com",
                client_organisation="XYZ Pvt Ltd")
    base.update(kw)
    return base


class LogicTests(unittest.TestCase):
    def test_full_address_in_internal_list_makes_that_sender_internal(self):
        d = ("affiliate.example", "extpartner@gmail.example")
        self.assertTrue(logic.is_internal("Extpartner@Gmail.example", d))
        self.assertFalse(logic.is_internal("someone.else@gmail.com", d))
        self.assertTrue(logic.is_internal("x@affiliate.example", d))

    def test_outlook_mailto_and_cid_clutter_is_removed_from_the_body(self):
        body = "To: Isha <isha@lumen.com<mailto:isha@lumen.com>> [cid:abc123] Hello"
        m = msg(body)
        m["from_name"] = ""
        text = logic.build_email_text(m, internal_domains=("firm.example",))
        self.assertIn("To: Isha <isha@lumen.com>", text)
        self.assertNotIn("cid:", text)
        self.assertNotIn("mailto", text)

    def test_clean_email_rules(self):
        text = "contact rahul@abclegal.com and priya@firm.example"
        d = ("firm.example",)
        self.assertEqual(logic.clean_email("Rahul@ABCLegal.com", text, d), "rahul@abclegal.com")
        self.assertIsNone(logic.clean_email("made.up@abclegal.com", text, d))   # not in message
        self.assertIsNone(logic.clean_email("priya@firm.example", text, d))    # internal
        self.assertIsNone(logic.clean_email("not-an-email", text, d))

    def test_practice_area_text_helpers(self):
        self.assertEqual(logic.area_values("IP"), ["IP"])
        self.assertEqual(logic.area_values(["IP", {"name": "Tax"}, None]), ["IP", "Tax"])
        self.assertEqual(logic.merge_lines("Tax\r\nIP", ["ip", "Corporate, Finance"]),
                         "Tax\nIP\nCorporate, Finance")                     # comma kept, no dup
        self.assertEqual(logic.merge_lines(None, []), "")

    def test_pick_deals_returns_all_newest_first(self):
        deals = [{"id": "a", "Created_Time": "2026-11-21T10:00:00+05:30", "Owner": {"id": "U1"}},
                 {"id": "b", "Created_Time": "2026-11-25T10:00:00+05:30", "Owner": {"id": "U1"}},
                 {"id": "c", "Created_Time": "2026-11-23T10:00:00+05:30", "Owner": {"id": "U2"}}]
        got = logic.pick_deals(deals, date(2026, 11, 20), lambda i: False, 3, 90, owner_id=["U1"])
        self.assertEqual([d["id"] for d in got], ["b", "a"])
        got = logic.pick_deals(deals, date(2026, 11, 20), lambda i: False, 3, 90)
        self.assertEqual([d["id"] for d in got], ["b", "c", "a"])

    def test_internal_domain_and_owner_candidates(self):
        d = ("firm.example", "affiliate.example")
        self.assertTrue(logic.is_internal("A@Affiliate.example", d))
        self.assertTrue(logic.is_internal("a@mail.firm.example", d))
        self.assertFalse(logic.is_internal("a@notfirm.example", d))
        self.assertFalse(logic.is_internal("garbage", d))
        m = {"from": "x@out.com", "to": ["referral@firm.example", "p@firm.example"],
             "cc": ["q@affiliate.example", "P@firm.example"]}
        self.assertEqual(logic.owner_candidates(m, d, exclude=["referral@firm.example"]),
                         ["p@firm.example", "q@affiliate.example"])

    def test_email_text_carries_sender_type_and_name(self):
        m = {"from": "r@abc.com", "from_name": "Rahul", "to": [], "cc": [], "received": "x",
             "subject": "s", "body": "b"}
        t = logic.build_email_text(m, 1000, ("firm.example",))
        self.assertIn("From: Rahul <r@abc.com>", t)
        self.assertIn("Sender type: EXTERNAL", t)

    def test_source_key_is_stable_and_distinct(self):
        a = logic.build_source_key("Incoming", "e:a@x.com", "e:b@y.com", "c1")
        self.assertEqual(a, logic.build_source_key("Incoming", "e:a@x.com", "e:b@y.com", "c1"))
        self.assertNotEqual(a, logic.build_source_key("Outgoing", "e:a@x.com", "e:b@y.com", "c1"))
        self.assertNotEqual(a, logic.build_source_key("Incoming", "e:a@x.com", "e:z@y.com", "c1"))

    def test_identity_falls_back_to_name_and_org(self):
        self.assertEqual(logic.identity(None, "Meera  Shah", "XYZ Pvt. Ltd"), "n:meera shah|xyz pvt ltd")

    def test_pick_deal_window_and_linked(self):
        deals = [
            {"id": "d1", "Created_Time": "2026-11-21T10:00:00+05:30"},
            {"id": "d2", "Created_Time": "2026-11-25T10:00:00+05:30"},
            {"id": "d3", "Created_Time": "2026-01-01T10:00:00+05:30"},   # outside window
        ]
        got = logic.pick_deal(deals, date(2026, 11, 20), lambda i: False, 3, 90)
        self.assertEqual(got["id"], "d2")                                 # newest
        got = logic.pick_deal(deals, date(2026, 11, 20), lambda i: i == "d2", 3, 90)
        self.assertEqual(got["id"], "d1")                                 # d2 already linked
        self.assertIsNone(logic.pick_deal(deals[2:], date(2026, 11, 20), lambda i: False, 3, 90))

    def test_pick_deal_prefers_same_owner_and_can_require_it(self):
        deals = [
            {"id": "old", "Created_Time": "2026-11-21T10:00:00+05:30", "Owner": {"id": "U1"}},
            {"id": "new", "Created_Time": "2026-11-25T10:00:00+05:30", "Owner": {"id": "U2"}},
        ]
        ref, no = date(2026, 11, 20), (lambda i: False)
        self.assertEqual(logic.pick_deal(deals, ref, no, 3, 90, owner_id="U1")["id"], "old")
        self.assertEqual(logic.pick_deal(deals, ref, no, 3, 90, owner_id="U9")["id"], "new")   # prefer, not require
        self.assertIsNone(logic.pick_deal(deals, ref, no, 3, 90, owner_id="U9", require_owner=True))
        self.assertIsNone(logic.pick_deal(deals, ref, no, 3, 90, owner_id=None, require_owner=True))

    def test_escaping(self):
        self.assertEqual(logic.esc_coql("a'b"), "a\\'b")
        self.assertEqual(logic.esc_criteria("a(b),c"), "a\\(b\\)\\,c")


class ProcessorTests(unittest.TestCase):
    def setUp(self):
        self.z = FakeZoho()

    def run_one(self, items, m=None, cfg=None):
        p = Processor(cfg or CFG, self.z, lambda text: {"referrals": items})
        return p.process_message(m or msg(BODY))

    def matched_world(self):
        self.z.contacts = {
            "rahul@abclegal.com": {"id": "P1", "Account_Name": {"id": "A1", "name": "ABC Legal LLP"}},
            "meera@xyz.com": {"id": "C1", "Account_Name": {"id": "A2", "name": "XYZ Private Limited"}},
        }
        self.z.users = {"priya@firm.example": "U1"}

    def test_staff_conversation_with_the_alias_only_copied_in(self):
        self.matched_world()
        m = msg("Hi Rahul, following up on the data room for Meera's company.")
        m["to"] = ["rahul@abclegal.com"]
        m["cc"] = ["meera@xyz.com", "referral@firm.example"]
        res = self.run_one([item()], m=m)
        self.assertEqual(res[0]["status"], "saved")
        f = self.z.saved[0]
        self.assertEqual(f[F["partner_contact"]], {"id": "P1"})
        self.assertEqual(f[F["client_contact"]], {"id": "C1"})
        self.assertEqual(res[0]["owner_ids"], ["U1"])           # the staff From person

    def test_names_in_to_and_cc_reach_the_ai(self):
        m = msg("hello")
        m["to"], m["cc"] = ["rahul@abclegal.com"], ["meera@xyz.com"]
        m["names"] = {"rahul@abclegal.com": "Rahul Sharma"}
        t = logic.build_email_text(m, 1000, ("firm.example",))
        self.assertIn("To: Rahul Sharma <rahul@abclegal.com>", t)
        self.assertIn("Cc: meera@xyz.com", t)                    # no name known: bare address

    def test_incoming_all_matched_with_deal_and_owner(self):
        self.matched_world()
        self.z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30",
                                 "Owner": {"id": "U1"}}]}
        res = self.run_one([item()])
        self.assertEqual(res[0]["status"], "saved")
        f = self.z.saved[0]
        # people in the email trail are Contacts, their companies are Accounts
        self.assertEqual(f[F["partner_contact"]], {"id": "P1"})
        self.assertEqual(f[F["partner_account"]], {"id": "A1"})
        self.assertEqual(f[F["client_contact"]], {"id": "C1"})
        self.assertEqual(f[F["client_account"]], {"id": "A2"})
        # the From person is the firm owner, in every user field
        owners_ok(self, f, ["U1"])
        self.assertEqual(f[F["deal"]], [{CFG.deal_child_lookup: {"id": "D1"}}])
        self.assertEqual(f[F["outcome"]], "Open")
        for k in ("partner_contact_u", "partner_email_u", "partner_org_u",
                  "client_contact_u", "client_email_u", "client_org_u"):
            self.assertNotIn(F[k], f)                                # nothing unmatched
        self.assertIn("Incoming | ABC Legal LLP", f[F["name"]])

    def test_from_person_is_never_the_partner(self):
        self.z.users = {"priya@firm.example": "U1"}
        self.run_one([item()])
        created = self.z.created_partners[0]
        self.assertEqual(created[CFG.partner_fields["email_u"]], "rahul@abclegal.com")
        self.assertNotIn("priya@firm.example", str(created))
        self.assertNotIn("priya@firm.example", str(self.z.saved[0]))
        self.assertEqual(created[CFG.partner_fields["owner"]], {"id": "U1"})   # firm owner
        self.assertEqual(self.z.partner_links, [("p1", "r1")])

    def test_unmatched_partner_kept_as_text(self):
        self.z.contacts = {"meera@xyz.com": {"id": "C1"}}
        self.run_one([item()])
        f = self.z.saved[0]
        self.assertNotIn(F["partner_contact"], f)
        self.assertNotIn(F["partner_account"], f)
        self.assertEqual(f[F["partner_contact_u"]], "Rahul Sharma")
        self.assertEqual(f[F["partner_email_u"]], "rahul@abclegal.com")
        self.assertEqual(f[F["partner_org_u"]], "ABC Legal")
        self.assertNotIn(F["deal"], f)

    def test_account_found_by_exact_name_when_no_contact(self):
        self.z.accounts = {"ABC Legal": {"id": "A9", "Account_Name": "ABC Legal"}}
        self.run_one([item()])
        f = self.z.saved[0]
        self.assertEqual(f[F["partner_account"]], {"id": "A9"})
        self.assertNotIn(F["partner_org_u"], f)                       # lookup replaces the text
        self.assertEqual(f[F["partner_email_u"]], "rahul@abclegal.com")   # contact still unmatched

    def test_account_only_deal_match_needs_same_owner(self):
        self.z.accounts = {"XYZ Pvt Ltd": {"id": "A2", "Account_Name": "XYZ Pvt Ltd"}}
        self.z.users = {"priya@firm.example": "U1"}
        deal = {"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30"}
        self.z.account_deals = {"A2": [dict(deal, Owner={"id": "U2"})]}
        self.run_one([item()])
        self.assertNotIn(F["deal"], self.z.saved[0])                  # other owner: weak match refused
        self.z.saved.clear()
        self.z.account_deals = {"A2": [dict(deal, Owner={"id": "U1"})]}
        self.run_one([item()])
        self.assertEqual(self.z.saved[0][F["deal"]], [{CFG.deal_child_lookup: {"id": "D1"}}])

    def test_outgoing_is_not_tracked_and_has_no_deal(self):
        self.matched_world()
        self.z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30"}]}
        self.run_one([item(direction="Outgoing")])
        f = self.z.saved[0]
        self.assertEqual(f[F["outcome"]], "Not Tracked")
        self.assertNotIn(F["deal"], f)

    def test_external_sender_is_the_partner_and_owner_comes_from_recipients(self):
        # Partner wrote directly. Even if the AI returned someone else as partner,
        # the From person is the partner.
        self.z.users = {"priya@firm.example": "U1"}
        self.z.contacts = {"rahul@abclegal.com": {"id": "P1", "Account_Name": {"id": "A1", "name": "ABC Legal LLP"}}}
        m = msg(BODY, sender="rahul@abclegal.com")
        m["from_name"] = "Rahul Sharma"
        m["cc"] = ["priya@firm.example"]
        res = self.run_one([item(partner_name="Somebody Else", partner_email="other@abclegal.com")], m)
        self.assertEqual(res[0]["status"], "saved")
        self.assertEqual(res[0]["sender_kind"], "external (partner)")
        f = self.z.saved[0]
        self.assertEqual(f[F["partner_contact"]], {"id": "P1"})
        self.assertEqual(f[F["partner_account"]], {"id": "A1"})
        owners_ok(self, f, ["U1"])                              # internal Cc person

    def test_external_sender_unmatched_partner_uses_from_name_and_email(self):
        m = msg(BODY, sender="rahul@abclegal.com")
        m["from_name"] = "Rahul Sharma"
        self.run_one([item(partner_name=None, partner_email=None, partner_organisation=None)], m)
        f = self.z.saved[0]
        self.assertEqual(f[F["partner_contact_u"]], "Rahul Sharma")
        self.assertEqual(f[F["partner_email_u"]], "rahul@abclegal.com")
        for k in ("owner", "partner_user", "record_owner"):
            self.assertNotIn(F[k], f)                          # no internal person, no owner

    def test_external_sender_cannot_also_be_the_client(self):
        m = msg(BODY, sender="meera@xyz.com")
        res = self.run_one([item(client_email="meera@xyz.com")], m)
        self.assertEqual(res[0]["status"], "skipped")

    def test_affiliate_forwarder_is_internal_and_falls_back_to_zoho_user(self):
        # An affiliate address is internal. They are not a Zoho user, so the firm
        # person in To is the owner. The forwarder is never the partner.
        self.z.users = {"priya@firm.example": "U1"}
        m = msg(BODY, sender="intern@affiliate.example")
        m["to"] = ["referral@firm.example", "priya@firm.example"]
        res = self.run_one([item()], m)
        self.assertEqual(res[0]["sender_kind"], "internal")
        f = self.z.saved[0]
        owners_ok(self, f, ["U1"])
        self.assertNotIn("affiliate", str(f))

    def test_listed_gmail_sender_is_staff_and_the_partner_comes_from_the_text(self):
        cfg = Config(internal_domains=("firm.example", "affiliate.example", "extpartner@gmail.example"))
        self.z.contacts = {"rahul@abclegal.com": {"id": "P1", "Account_Name": {"id": "A1", "name": "ABC Legal LLP"}}}
        self.z.user_names = {"Priya Shah": "U1"}
        m = msg(BODY + " Priya Shah is the relationship owner.", sender="extpartner@gmail.example")
        res = self.run_one([item(firm_owners=[{"name": "Priya Shah", "email": None}])], m, cfg=cfg)
        self.assertEqual(res[0]["sender_kind"], "internal")
        f = self.z.saved[0]
        self.assertEqual(f[F["partner_contact"]], {"id": "P1"})
        self.assertNotIn("extpartner", str(f))
        owners_ok(self, f, ["U1"])

    def test_gmail_sender_not_listed_is_treated_as_the_partner(self):
        res = self.run_one([item()], msg(BODY, sender="extpartner@gmail.example"))
        self.assertEqual(res[0]["sender_kind"], "external (partner)")

    def test_internal_person_returned_as_partner_is_dropped(self):
        res = self.run_one([item(partner_name="Priya", partner_email="priya@firm.example")])
        self.assertEqual(res[0]["status"], "saved")              # no partner named, client is
        self.assertTrue(res[0]["partner_missing"])
        self.assertNotIn(F["partner_contact_u"], self.z.saved[0])
        self.z.saved.clear()
        res = self.run_one([item(partner_name="Priya", partner_email="priya@firm.example")],
                           cfg=Config(allow_missing_partner=False))
        self.assertEqual(res[0]["status"], "skipped")

    def test_tracker_or_mailbox_returned_as_client_is_dropped_even_if_not_internal_domain(self):
        cfg = Config(internal_domains=("affiliate.example",),
                     deal_tracker_addresses=("tech1@firm.example",),
                     mailbox="alias@affiliate.example")
        for bad in ("Tech1@firm.example", "Alias@affiliate.example"):
            res = self.run_one([item(client_email=bad)],
                               msg(BODY + " " + bad, sender="intern@affiliate.example"), cfg=cfg)
            self.assertEqual(res[0]["status"], "skipped", bad)

    def test_internal_from_with_no_zoho_user_sets_no_owner(self):
        self.run_one([item()])
        for k in ("owner", "partner_user", "record_owner"):
            self.assertNotIn(F[k], self.z.saved[0])

    def test_owner_named_in_email_is_used_when_from_is_not_a_zoho_user(self):
        self.z.users = {"ravi@firm.example": "U7"}
        body = BODY + " Ravi (ravi@firm.example) will handle this."
        m = msg(body, sender="assistant@firm.example")
        self.run_one([item(firm_owners=[{"name": None, "email": "ravi@firm.example"}])], m)
        self.assertEqual(self.z.saved[0][F["owner"]], [{F["owner"]: {"id": "U7"}}])
        # an owner email that is not in the email is ignored (never trusted blindly)
        self.z.saved.clear()
        self.run_one([item(firm_owners=[{"name": None, "email": "ravi@firm.example"}])], msg(BODY, sender="assistant@firm.example"))
        self.assertNotIn(F["owner"], self.z.saved[0])

    def test_owner_found_by_exact_name_and_tracker_is_never_the_owner(self):
        cfg = Config(deal_tracker_addresses=("tracker@firm.example",))
        self.z.user_names = {"Ravi Menon": "U7"}
        self.z.users = {"tracker@firm.example": "UT"}            # even if it were a user
        m = msg(BODY, sender="assistant@firm.example")
        m["cc"] = ["tracker@firm.example"]
        res = self.run_one([item(firm_owners=[{"name": "Ravi Menon", "email": None}])], m, cfg=cfg)
        self.assertEqual(self.z.saved[0][F["owner"]], [{F["owner"]: {"id": "U7"}}])
        self.assertTrue(res[0]["deal_tracker_marked"])

    def test_tracker_mark_lets_account_only_deal_match_without_owner(self):
        cfg = Config(deal_tracker_addresses=("tracker@firm.example",))
        self.z.accounts = {"XYZ Pvt Ltd": {"id": "A2", "Account_Name": "XYZ Pvt Ltd"}}
        self.z.users = {"priya@firm.example": "U1"}
        self.z.account_deals = {"A2": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30",
                                        "Owner": {"id": "U2"}}]}
        self.run_one([item()], cfg=cfg)                                     # not marked
        self.assertNotIn(F["deal"], self.z.saved[0])
        self.z.saved.clear()
        m = msg(BODY); m["cc"] = ["Tracker@firm.example"]
        self.run_one([item()], m, cfg=cfg)                                  # marked
        self.assertEqual(self.z.saved[0][F["deal"]], [{CFG.deal_child_lookup: {"id": "D1"}}])

    def test_deal_found_by_similar_name_needs_same_owner(self):
        self.z.users = {"priya@firm.example": "U1"}
        deal = {"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30"}
        self.z.name_deals = {"XYZ Pvt Ltd": [dict(deal, Owner={"id": "U2"})]}
        self.run_one([item()])
        self.assertNotIn(F["deal"], self.z.saved[0])                        # other owner
        self.z.saved.clear()
        self.z.name_deals = {"XYZ Pvt Ltd": [dict(deal, Owner={"id": "U1"})]}
        self.run_one([item()])
        self.assertEqual(self.z.saved[0][F["deal"]], [{CFG.deal_child_lookup: {"id": "D1"}}])

    def test_deal_practice_areas_copied_and_deal_owner_fills_missing_owner(self):
        self.matched_world()
        self.z.users = {}                                                   # no owner from email
        self.z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30",
                                 "Owner": {"id": "U5"}, "Practice_Areas": ["Corporate", "IP"]}]}
        self.run_one([item()])
        f = self.z.saved[0]
        self.assertEqual(f[F["practice_areas"]], "Corporate\nIP")      # one per line
        owners_ok(self, f, ["U5"])

    def test_with_a_deal_the_referral_owners_are_the_deal_owners(self):
        cfg = Config()
        cfg.deal_fields["owners"] = "Owner,Second_Owner"; cfg.deal_fields["practice_areas"] = "Practice_Areas"
        self.matched_world()                                                # priya = U1
        self.z.users["ravi@firm.example"] = "U7"
        self.z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30",
                                 "Owner": {"id": "U5"}, "Second_Owner": [{"id": "U8"}, {"id": "U1"}]}]}
        body = BODY + " Ravi ravi@firm.example is also on this."
        self.run_one([item(firm_owners=[{"name": None, "email": "ravi@firm.example"}])],
                     msg(body), cfg=cfg)
        owners_ok(self, self.z.saved[0], ["U5", "U8", "U1"])                # the Deal's owners only, no duplicates

    def test_deal_matched_on_any_of_its_owners(self):
        cfg = Config(); cfg.deal_fields["owners"] = "Owner,Second_Owner"
        self.z.users = {"priya@firm.example": "U1"}
        self.z.account_deals = {"A2": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30",
                                         "Owner": {"id": "U9"}, "Second_Owner": [{"id": "U1"}]}]}
        self.z.accounts = {"XYZ Pvt Ltd": {"id": "A2", "Account_Name": "XYZ Pvt Ltd"}}
        self.run_one([item()], cfg=cfg)
        self.assertEqual(self.z.saved[0][F["deal"]], [{cfg.deal_child_lookup: {"id": "D1"}}])

    def test_tracker_flag_is_stored_when_the_field_exists(self):
        cfg = Config(deal_tracker_addresses=("tracker@firm.example",))
        cfg.fields["tracker_marked"] = "Deal_Tracker_Marked"
        m = msg(BODY); m["cc"] = ["tracker@firm.example"]
        self.run_one([item()], m, cfg=cfg)
        self.assertIs(self.z.saved[0]["Deal_Tracker_Marked"], True)

    def test_every_matching_deal_is_linked_with_areas_and_owners_combined(self):
        self.matched_world()
        mk = lambda i, owner, pa, day: {"id": i, "Created_Time": f"2026-11-{day}T10:00:00+05:30",
                                        "Owner": {"id": owner}, "Practice_Areas": pa}
        self.z.deals = {"C1": [mk("D1", "U1", "Corporate", 22), mk("D2", "U5", "IP", 25),
                               mk("D3", "U1", "Corporate", 26),
                               mk("D4", "U1", "Tax", 28)]}
        self.z.linked = {"D4"}                                              # used by another referral
        res = self.run_one([item()])
        f = self.z.saved[0]
        # same-owner Deals only (D1, D3); newest first; D4 is taken; D2 has another owner
        self.assertEqual(f[F["deal"]], [{CFG.deal_child_lookup: {"id": "D3"}},
                                        {CFG.deal_child_lookup: {"id": "D1"}}])
        self.assertEqual(f[F["practice_areas"]], "Corporate")                # no duplicates
        self.assertEqual(res[0]["deal_ids"], ["D3", "D1"])

    def test_owner_entry_key_can_be_overridden(self):
        cfg = Config(owner_link_field="userlookup221_3")
        self.z.users = {"priya@firm.example": "U1"}
        self.run_one([item()], cfg=cfg)
        self.assertEqual(self.z.saved[0][cfg.fields["owner"]], [{"userlookup221_3": {"id": "U1"}}])

    def test_existing_owner_entries_read_the_nested_user_id_not_the_link_row_id(self):
        from referral_agent.dealmatch import _ids_in
        value = [{"id": "LINK1", "Referral_owners": {"id": "U1", "name": "A"}},
                 {"id": "LINK2", "Referral_owners": {"id": "U2"}}]
        self.assertEqual(_ids_in(value, ("Referral_owners",)), ["U1", "U2"])
        self.assertEqual(_ids_in([{"id": "U3"}]), ["U3"])

    def test_deals_are_capped(self):
        cfg = Config(max_deals_per_referral=2); cfg.deal_fields["practice_areas"] = "Practice_Areas"
        self.matched_world()
        self.z.deals = {"C1": [{"id": f"D{i}", "Created_Time": f"2026-11-{20 + i}T10:00:00+05:30",
                                 "Owner": {"id": "U1"}} for i in range(1, 6)]}
        self.run_one([item()], cfg=cfg)
        self.assertEqual(len(self.z.saved[0][cfg.fields["deal"]]), 2)

    def test_partner_gets_practice_areas_merged_not_replaced(self):
        cfg = Config(); cfg.deal_fields["practice_areas"] = "Practice_Areas"
        cfg.partner_fields["practice_areas"] = "Practice_Areas"
        self.matched_world()
        self.z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30",
                                 "Owner": {"id": "U1"}, "Practice_Areas": "IP"}]}
        self.z.partners = [{"id": "p9", cfg.partner_fields["account"]: {"id": "A1"},
                            cfg.partner_fields["name"]: "ABC Legal LLP",
                            "Practice_Areas": "Tax\nIP"}]
        self.run_one([item()], cfg=cfg)
        self.assertNotIn(("p9", {"Practice_Areas": "Tax\nIP"}), self.z.updates)
        merged = [u for u in self.z.updates if "Practice_Areas" in u[1]]
        self.assertEqual(merged, [])                                        # IP already there
        self.z.partners[0]["Practice_Areas"] = "Tax"
        self.z.saved.clear()
        self.run_one([item()], cfg=cfg)
        self.assertIn(("p9", {"Practice_Areas": "Tax\nIP"}), self.z.updates)

    def test_new_partner_is_created_with_practice_areas(self):
        cfg = Config(); cfg.deal_fields["practice_areas"] = "Practice_Areas"
        cfg.partner_fields["practice_areas"] = "Practice_Areas"
        self.matched_world()
        self.z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30",
                                 "Owner": {"id": "U1"}, "Practice_Areas": "IP"}]}
        self.z.partners = []
        self.run_one([item()], cfg=cfg)
        self.assertEqual(self.z.created_partners[0]["Practice_Areas"], "IP")

    def test_practice_areas_switched_off(self):
        cfg = Config(); cfg.deal_fields["practice_areas"] = "Practice_Areas"; cfg.fields["practice_areas"] = ""
        self.matched_world()
        self.z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30",
                                 "Owner": {"id": "U1"}, "Practice_Areas": ["IP"]}]}
        self.run_one([item()], cfg=cfg)
        self.assertNotIn("Practice_Areas", self.z.saved[0])

    def test_switched_off_field_is_not_written(self):
        cfg = Config()
        cfg.fields["partner_user"] = ""
        self.z.users = {"priya@firm.example": "U1"}
        self.run_one([item()], cfg=cfg)
        self.assertNotIn("", self.z.saved[0])
        self.assertIn(F["owner"], self.z.saved[0])

    def test_partner_module_failure_does_not_fail_the_referral(self):
        self.z.fail_partner = True
        res = self.run_one([item()])
        self.assertEqual(res[0]["status"], "saved")
        self.assertIn("referring_partner_error", res[0])

    def test_unclear_and_missing_are_skipped(self):
        self.assertEqual(self.run_one([item(direction="Unclear")])[0]["status"], "skipped")
        self.assertEqual(self.run_one([item(client_name=None, client_email=None)])[0]["status"], "skipped")
        self.assertEqual(self.z.saved, [])

    def test_invented_email_is_dropped(self):
        self.run_one([item(client_email="invented@xyz.com")])
        f = self.z.saved[0]
        self.assertIsNone(f[F["client_email_u"]])                    # fell back to name only
        self.assertEqual(f[F["client_contact_u"]], "Meera Shah")

    def test_already_processed_message_skips_ai(self):
        self.z.seen_msgs.add("<abc@x>")
        def boom(text): raise AssertionError("AI must not be called")
        res = Processor(CFG, self.z, boom).process_message(msg(BODY))
        self.assertEqual(res[0]["status"], "skipped")

    def test_existing_key_is_not_duplicated(self):
        self.run_one([item()])
        key = self.z.saved[0][F["source_key"]]
        self.z.saved.clear(); self.z.recent[key[:64]] = "R-old"
        res = self.run_one([item()])
        self.assertEqual(res[0]["status"], "exists")
        self.assertEqual(res[0]["id"], "R-old")
        self.assertEqual(self.z.saved, [])

    def test_the_same_referral_sent_again_in_a_new_conversation_is_not_duplicated(self):
        self.run_one([item()])
        key = self.z.saved[0][F["source_key"]]
        self.z.saved.clear(); self.z.recent[key[:64]] = "R1"
        again = msg(BODY); again["internet_message_id"] = "<second@x>"; again["conversation_id"] = "conv-2"
        self.assertEqual(self.run_one([item()], again)[0]["status"], "exists")
        self.assertEqual(self.z.saved, [])

    def test_the_stored_key_is_the_base_key_plus_the_date_and_the_window_is_applied(self):
        self.run_one([item()])
        key = self.z.saved[0][F["source_key"]]
        self.assertRegex(key, r"^[0-9a-f]{64}-2026-11-20$")
        self.assertEqual(set(self.z.recent_since), {"2026-11-06"})     # 14 days before 20 Nov

    def test_another_client_from_the_same_partner_is_a_separate_referral(self):
        self.run_one([item()])
        key = self.z.saved[0][F["source_key"]]
        self.z.saved.clear(); self.z.recent[key[:64]] = "R1"
        res = self.run_one([item(client_name="Anil Rao", client_email="anil@pqr.com",
                                 client_organisation="PQR")], msg(BODY + " Anil Rao anil@pqr.com of PQR."))
        self.assertEqual(res[0]["status"], "saved")

    def test_an_old_style_conversation_key_is_still_recognised(self):
        self.run_one([item()])
        legacy = logic.build_source_key(
            "Incoming", logic.identity("rahul@abclegal.com", "Rahul Sharma", "ABC Legal LLP"),
            logic.identity("meera@xyz.com", "Meera Shah", "XYZ Pvt Ltd"), "conv1")
        self.z.saved.clear(); self.z.keys.add(legacy)
        self.assertEqual(self.run_one([item()])[0]["status"], "exists")

    def test_two_clients_in_one_email_make_two_referrals(self):
        body = BODY + " Also Anil Rao anil@pqr.com of PQR."
        res = self.run_one([item(), item(client_name="Anil Rao", client_email="anil@pqr.com",
                                         client_organisation="PQR")], msg(body))
        self.assertEqual([r["status"] for r in res], ["saved", "saved"])
        self.assertNotEqual(self.z.saved[0][F["source_key"]], self.z.saved[1][F["source_key"]])

    def test_one_failure_does_not_stop_the_other(self):
        orig = self.z.upsert_referral
        calls = {"n": 0}
        def flaky(fields):
            calls["n"] += 1
            if calls["n"] == 1: raise RuntimeError("zoho down")
            return orig(fields)
        self.z.upsert_referral = flaky
        body = BODY + " Also Anil Rao anil@pqr.com."
        res = self.run_one([item(), item(client_name="Anil", client_email="anil@pqr.com")], msg(body))
        self.assertEqual([r["status"] for r in res], ["failed", "saved"])


class RetryTests(unittest.TestCase):
    def row(self, **over):
        base = {"id": "R1", F["direction"]: "Incoming", F["date"]: "2026-11-20",
                F["outcome"]: "Open",
                F["partner_contact"]: {"id": "P1"}, F["partner_account"]: {"id": "A1"},
                F["client_contact"]: None, F["client_account"]: None, F["deal"]: None,
                F["partner_email_u"]: None, F["client_email_u"]: "meera@xyz.com",
                F["partner_org_u"]: None, F["client_org_u"]: "XYZ Pvt Ltd",
                F["owner"]: {"id": "U1"}}
        base.update(over)
        return base

    def test_links_new_contact_account_and_deal(self):
        z = FakeZoho()
        z.contacts = {"meera@xyz.com": {"id": "C1", "Account_Name": {"id": "A2", "name": "XYZ Private Limited"}}}
        z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30", "Owner": {"id": "U1"}}]}
        z.to_retry = [self.row()]
        self.assertEqual(run_retry(CFG, z), 1)
        rid, upd = z.updates[0]
        self.assertEqual(upd[F["client_contact"]], {"id": "C1"})
        self.assertEqual(upd[F["client_account"]], {"id": "A2"})
        self.assertIsNone(upd[F["client_email_u"]])
        self.assertIsNone(upd[F["client_contact_u"]])
        self.assertIsNone(upd[F["client_org_u"]])                    # text cleared once linked
        self.assertEqual(upd[F["deal"]], [{CFG.deal_child_lookup: {"id": "D1"}}])
        self.assertNotIn(F["practice_areas"], upd)                   # deal has none

    def test_retry_copies_practice_areas_from_deal(self):
        z = FakeZoho()
        z.contacts = {"meera@xyz.com": {"id": "C1", "Account_Name": {"id": "A2", "name": "XYZ"}}}
        z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30",
                           "Owner": {"id": "U1"}, "Practice_Areas": ["Tax"]}]}
        z.to_retry = [self.row()]
        run_retry(CFG, z)
        self.assertEqual(z.updates[0][1][F["practice_areas"]], "Tax")

    def test_retry_uses_relaxed_rule_when_tracker_flag_stored(self):
        cfg = Config(); cfg.fields["tracker_marked"] = "Deal_Tracker_Marked"
        z = FakeZoho()
        z.accounts = {"XYZ Pvt Ltd": {"id": "A2", "Account_Name": "XYZ Pvt Ltd"}}
        z.account_deals = {"A2": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30", "Owner": {"id": "U2"}}]}
        z.to_retry = [self.row(**{"Deal_Tracker_Marked": True})]
        run_retry(cfg, z)
        self.assertIn(cfg.fields["deal"], z.updates[0][1])

    def test_retry_adds_only_new_deals_and_merges_areas(self):
        z = FakeZoho()
        z.contacts = {"meera@xyz.com": {"id": "C1", "Account_Name": {"id": "A2", "name": "XYZ"}}}
        mk = lambda i, pa, day: {"id": i, "Created_Time": f"2026-11-{day}T10:00:00+05:30",
                                  "Owner": {"id": "U1"}, "Practice_Areas": pa}
        z.deals = {"C1": [mk("D1", "Corporate", 22), mk("D2", "IP", 25)]}
        z.linked = {"D1"}                                   # already on this referral
        z.to_retry = [self.row(**{F["deal"]: [{"id": "L1"}], F["practice_areas"]: "Corporate",
                                  F["client_contact"]: {"id": "C1"}})]
        run_retry(CFG, z)
        upd = z.updates[0][1]
        self.assertEqual(upd[F["deal"]], [{CFG.deal_child_lookup: {"id": "D2"}}])
        self.assertEqual(upd[F["practice_areas"]], "Corporate\nIP")

    def test_a_converted_referral_still_gets_new_deals(self):
        z = FakeZoho()
        z.contacts = {"meera@xyz.com": {"id": "C1", "Account_Name": {"id": "A2", "name": "XYZ"}}}
        z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30", "Owner": {"id": "U1"}}]}
        z.to_retry = [self.row(**{F["outcome"]: "Converted"})]
        run_retry(CFG, z)
        self.assertEqual(z.updates[0][1][F["deal"]], [{CFG.deal_child_lookup: {"id": "D1"}}])

    def test_an_outgoing_referral_gets_no_deals(self):
        z = FakeZoho()
        z.contacts = {"meera@xyz.com": {"id": "C1", "Account_Name": {"id": "A2", "name": "XYZ"}}}
        z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30", "Owner": {"id": "U1"}}]}
        z.to_retry = [self.row(**{F["direction"]: "Outgoing", F["outcome"]: "Not Tracked"})]
        run_retry(CFG, z)
        self.assertNotIn(F["deal"], z.updates[0][1])

    def test_account_found_by_name_later_but_deal_needs_owner(self):
        z = FakeZoho()
        z.accounts = {"XYZ Pvt Ltd": {"id": "A2", "Account_Name": "XYZ Pvt Ltd"}}
        z.account_deals = {"A2": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30", "Owner": {"id": "U2"}}]}
        z.to_retry = [self.row()]
        run_retry(CFG, z)
        upd = z.updates[0][1]
        self.assertEqual(upd[F["client_account"]], {"id": "A2"})
        self.assertNotIn(F["deal"], upd)                              # other owner: not linked

    def test_nothing_to_do_makes_no_update(self):
        z = FakeZoho()
        z.to_retry = [self.row(**{F["client_email_u"]: "nobody@x.com", F["client_org_u"]: None})]
        self.assertEqual(run_retry(CFG, z), 0)


class FakeGraph:
    def __init__(self, msgs): self.msgs = msgs
    def recent_messages(self): return iter(self.msgs)


class RunTests(unittest.TestCase):
    def test_poll_counts_failed_messages(self):
        z = FakeZoho()
        good, bad = msg(BODY), dict(msg(BODY), internet_message_id="<bad@x>")
        def extract(text): return {"referrals": [item()]}
        p = Processor(CFG, z, extract)
        orig = z.referral_exists_for_message
        def boom(mid):
            if mid == "<bad@x>": raise RuntimeError("zoho down")
            return orig(mid)
        z.referral_exists_for_message = boom
        self.assertEqual(run.poll_once(FakeGraph([good, bad]), p), 1)
        self.assertEqual(len(z.saved), 1)                      # the good one still saved

    def test_retry_job_does_not_need_mailbox_or_ai_settings(self):
        cfg = Config(zoho_client_id="a", zoho_client_secret="b", zoho_refresh_token="c")
        cfg.validate(for_job="retry")                           # must not raise
        with self.assertRaises(RuntimeError):
            cfg.validate(for_job="poll")

    def test_bad_command_returns_2(self):
        self.assertEqual(run.main(["run.py"]), 2)
        self.assertEqual(run.main(["run.py", "nope"]), 2)


class FakeResp:
    def __init__(self, status=200, payload=None):
        self.status_code, self._p, self.ok, self.text = status, payload or {}, status < 400, ""
    def json(self): return self._p


class FakeHttp:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []
    def post(self, url, **kw):
        self.calls.append(("POST", url)); return FakeResp(200, {"access_token": "tok", "expires_in": 3600})
    def request(self, method, url, **kw):
        self.calls.append((method, url, kw)); return self.responses.pop(0)


class ZohoClientTests(unittest.TestCase):
    def test_204_means_no_match(self):
        z = Zoho(CFG, FakeHttp([FakeResp(204)]))
        self.assertIsNone(z.find_contact_by_email("a@b.com"))

    def test_multiple_contact_matches_are_not_linked(self):
        z = Zoho(CFG, FakeHttp([FakeResp(200, {"data": [{"id": 1}, {"id": 2}]})]))
        self.assertIsNone(z.find_contact_by_email("a@b.com"))

    def test_single_match_and_search_covers_secondary_email(self):
        http = FakeHttp([FakeResp(200, {"data": [{"id": "9"}]})])
        z = Zoho(CFG, http)
        self.assertEqual(z.find_contact_by_email("a@b.com")["id"], "9")
        crit = http.calls[-1][2]["params"]["criteria"]
        self.assertIn("Email:equals:a@b.com", crit)
        self.assertIn("Secondary_Email:equals:a@b.com", crit)

    def test_token_is_cached_and_refreshed_on_401(self):
        http = FakeHttp([FakeResp(204), FakeResp(204)])
        z = Zoho(CFG, http)
        z.find_contact_by_email("a@b.com"); z.find_contact_by_email("c@d.com")
        self.assertEqual(sum(1 for c in http.calls if c[0] == "POST"), 1)   # one token fetch
        http2 = FakeHttp([FakeResp(401), FakeResp(204)])
        z2 = Zoho(CFG, http2)
        self.assertIsNone(z2.find_contact_by_email("a@b.com"))
        self.assertEqual(sum(1 for c in http2.calls if c[0] == "POST"), 2)  # refreshed once


class PartnerStatsTests(unittest.TestCase):
    def setUp(self):
        self.z = FakeZoho()
        self.z.p_referrals = {"p1": ["r1", "r2"]}
        self.z.r_dates = {"r1": "2026-11-20", "r2": "2026-12-01"}
        self.z.r_deals = {"r1": ["d1", "d2"], "r2": ["d2", "d3"]}
        self.z.deal_rows = {
            "d1": {"id": "d1", "Deal_Name": "Test SPA", "Stage": "Closed Won", "Amount": 250000},
            "d2": {"id": "d2", "Deal_Name": "Benton", "Stage": "Qualification", "Amount": 50000},
            "d3": {"id": "d3", "Deal_Name": "Lease", "Stage": "closed won", "Amount": None},
        }

    def test_compute_counts_value_dates_and_summary(self):
        from referral_agent.partnerstats import compute_stats
        deals = [self.z.deal_rows[i] for i in ("d1", "d2", "d3")]
        out = compute_stats(CFG, ["2026-11-20", "2026-12-01"], deals, referral_count=2)
        self.assertEqual(out["Total_Referrals"], 2)
        self.assertEqual(out["Total_Deals"], 3)
        self.assertEqual(out["Converted_Deals"], 2)            # stage match ignores case
        self.assertEqual(out["Won_Deal_Value"], 250000.0)
        self.assertEqual(out["Last_Referral_Date"], "2026-12-01")
        self.assertIn("Benton | Qualification | 50,000", out["Deals_Summary"])

    def test_empty_partner_gives_zeros_and_no_date(self):
        from referral_agent.partnerstats import compute_stats
        out = compute_stats(CFG, [], [], referral_count=0)
        self.assertEqual((out["Total_Referrals"], out["Total_Deals"], out["Converted_Deals"]), (0, 0, 0))
        self.assertIsNone(out["Last_Referral_Date"])

    def test_switched_off_field_is_not_written(self):
        from referral_agent.partnerstats import compute_stats
        cfg = Config(partner_fields={**CFG.partner_fields, "deals_summary": "", "won_deal_value": ""})
        out = compute_stats(cfg, [], [], referral_count=0)
        self.assertNotIn("Deals_Summary", out)
        self.assertNotIn("Won_Deal_Value", out)

    def test_refresh_writes_to_the_partner_and_dedupes_deals(self):
        from referral_agent.partnerstats import refresh_partner_stats
        refresh_partner_stats(self.z, CFG, "p1")
        pid, fields = self.z.updates[-1]
        self.assertEqual(pid, "p1")
        self.assertEqual(fields["Total_Deals"], 3)             # d2 is on two referrals, counted once

    def test_refresh_includes_a_just_saved_referral(self):
        from referral_agent.partnerstats import refresh_partner_stats
        refresh_partner_stats(self.z, CFG, "p1", extra_referral_ids=["r9"])
        self.assertEqual(self.z.updates[-1][1]["Total_Referrals"], 3)

    def test_refresh_all_survives_one_failure(self):
        from referral_agent.partnerstats import refresh_all_partners
        self.z.p_referrals = {"p1": ["r1"], "p2": ["r2"]}
        calls = []
        orig = self.z.partner_referral_ids
        def flaky(pid):
            calls.append(pid)
            if pid == "p1": raise RuntimeError("boom")
            return orig(pid)
        self.z.partner_referral_ids = flaky
        done, failed = refresh_all_partners(self.z, CFG)
        self.assertEqual((done, failed), (1, 1))
        self.assertEqual(calls, ["p1", "p2"])

    def test_processor_refreshes_stats_after_linking(self):
        z = self.z
        z.contacts["meera@xyz.com"] = {"id": "c1", "Account_Name": {"id": "a2", "name": "XYZ"}}
        Processor(CFG, z, lambda t: {"referrals": [item()]}).process_message(msg(BODY))
        self.assertTrue(any("Total_Referrals" in f for _, f in z.updates))

    def test_stats_failure_does_not_fail_the_referral(self):
        self.z.fail_stats = True
        res = Processor(CFG, self.z, lambda t: {"referrals": [item()]}).process_message(msg(BODY))
        self.assertEqual(res[0]["status"], "saved")
        self.assertIn("partner_stats_error", res[0])

    def test_retry_refreshes_all_partners_even_if_stats_fail(self):
        self.z.fail_stats = True
        run_retry(CFG, self.z)            # must not raise
        self.z.fail_stats = False
        run_retry(CFG, self.z)
        self.assertTrue(any("Total_Referrals" in f for _, f in self.z.updates))


if __name__ == "__main__":
    unittest.main()

    

class DealSyncTests(unittest.TestCase):
    """Owners and the client follow the Deals linked to a referral."""
    def world(self, owners_now, deals, referral=None, outcome="Open"):
        z = FakeZoho()
        row = {"id": "R1", F["outcome"]: outcome}
        row.update(referral or {})
        z.by_outcome = {outcome: [row]}
        z.r_deals = {"R1": [d["id"] for d in deals]}
        z.deal_rows = {d["id"]: d for d in deals}
        z.r_owners = {"R1": [{F["owner"]: {"id": u}, "id": "L-" + u} for u in owners_now]}
        return z

    def deal(self, did, owner, stage="Qualification", contact=None, account=None):
        return {"id": did, "Deal_Name": did, "Stage": stage, "Amount": 1, "Owner": {"id": owner},
                "Contact_Name": {"id": contact} if contact else None,
                "Account_Name": {"id": account} if account else None}

    def owners_written(self, z):
        return [u[F["owner"]] for _, u in z.updates if F["owner"] in u]

    def test_one_deal_gives_one_owner_replacing_the_from_person(self):
        z = self.world(["U1"], [self.deal("D1", "U5")])
        refresh_outcomes(z, CFG)
        # add the Deal's owner, remove the From person by its link row id
        self.assertEqual(self.owners_written(z),
                         [[{F["owner"]: {"id": "U5"}}, {"id": "L-U1", "_delete": None}]])
        self.assertEqual(z.updates[0][1][F["record_owner"]], {"id": "U5"})

    def test_only_the_missing_owners_are_sent_so_zoho_sees_no_duplicate(self):
        z = self.world(["U5"], [self.deal("D1", "U5"), self.deal("D2", "U6"), self.deal("D3", "U6")])
        refresh_outcomes(z, CFG)
        self.assertEqual(self.owners_written(z), [[{F["owner"]: {"id": "U6"}}]])

    def test_an_owner_that_is_no_longer_a_deal_owner_is_removed(self):
        z = self.world(["U5", "U9"], [self.deal("D1", "U5")])
        refresh_outcomes(z, CFG)
        self.assertEqual(self.owners_written(z), [[{"id": "L-U9", "_delete": None}]])

    def test_owners_already_matching_the_deals_are_not_rewritten(self):
        z = self.world(["U6", "U5"], [self.deal("D1", "U5"), self.deal("D2", "U6")])
        refresh_outcomes(z, CFG)
        self.assertEqual(z.updates, [])

    def test_a_referral_without_deals_keeps_its_owners(self):
        z = self.world(["U1"], [])
        refresh_outcomes(z, CFG)
        self.assertEqual(z.updates, [])

    def test_unreadable_owners_skip_only_the_owner_change(self):
        z = self.world(["U1"], [self.deal("D1", "U5", stage="Closed Won")])
        def boom(rid): raise RuntimeError("zoho down")
        z.referral_owners = boom
        self.assertEqual(refresh_outcomes(z, CFG), 1)               # Outcome still updated
        self.assertEqual(self.owners_written(z), [])

    def test_empty_client_is_filled_from_deals_that_agree(self):
        ref = {F["client_contact"]: None, F["client_account"]: None}
        z = self.world(["U5"], [self.deal("D1", "U5", contact="C9", account="A9"),
                                self.deal("D2", "U5", contact="C9", account="A9")], ref)
        refresh_outcomes(z, CFG)
        upd = z.updates[0][1]
        self.assertEqual(upd[F["client_contact"]], {"id": "C9"})
        self.assertEqual(upd[F["client_account"]], {"id": "A9"})
        for k in ("client_contact_u", "client_email_u", "client_org_u"):
            self.assertIsNone(upd[F[k]])

    def test_deals_that_disagree_do_not_fill_the_client(self):
        ref = {F["client_contact"]: None, F["client_account"]: None}
        z = self.world(["U5"], [self.deal("D1", "U5", contact="C1", account="A1"),
                                self.deal("D2", "U5", contact="C2", account="A2")], ref)
        refresh_outcomes(z, CFG)
        self.assertEqual(z.updates, [])

    def test_a_matched_client_is_never_overwritten(self):
        ref = {F["client_contact"]: {"id": "C1"}, F["client_account"]: {"id": "A1"}}
        z = self.world(["U5"], [self.deal("D1", "U5", contact="C9", account="A9")], ref)
        refresh_outcomes(z, CFG)
        self.assertEqual(z.updates, [])

    def test_the_from_person_is_the_owner_when_there_is_no_deal(self):
        z = FakeZoho()
        z.contacts = {"meera@xyz.com": {"id": "C1", "Account_Name": {"id": "A2", "name": "XYZ"}}}
        z.users = {"priya@firm.example": "U1"}
        Processor(CFG, z, lambda text: {"referrals": [item()]}).process_message(msg(BODY))
        self.assertEqual(z.saved[0][F["owner"]], [{F["owner"]: {"id": "U1"}}])


class OutcomeTests(unittest.TestCase):
    def deal(self, did, stage):
        return {"id": did, "Deal_Name": did, "Stage": stage, "Amount": 1}

    def world(self, referral_outcome, stages):
        z = FakeZoho()
        z.by_outcome = {referral_outcome: [{"id": "R1", F["outcome"]: referral_outcome}]}
        z.r_deals = {"R1": [f"D{i}" for i in range(len(stages))]}
        z.deal_rows = {f"D{i}": self.deal(f"D{i}", s) for i, s in enumerate(stages)}
        return z

    def outcome_updates(self, z):
        return [u for rid, u in z.updates if F["outcome"] in u]

    def test_outcome_for(self):
        o = logic.outcome_for
        self.assertEqual(o(CFG, ["Closed Won"]), "Converted")
        self.assertEqual(o(CFG, ["closed won", "Closed Won"]), "Converted")
        self.assertEqual(o(CFG, ["Closed Lost"]), "Lost")
        self.assertEqual(o(CFG, ["Closed Lost", "Closed Lost to Competition"]), "Lost")
        self.assertEqual(o(CFG, ["Closed Lost", "Qualification"]), "Open")
        self.assertEqual(o(CFG, ["Qualification"]), "Open")
        self.assertEqual(o(CFG, [None]), "Open")
        self.assertIsNone(o(CFG, []))

    def test_one_won_deal_does_not_convert_while_another_is_still_open(self):
        o = logic.outcome_for
        self.assertEqual(o(CFG, ["Closed Won", "Qualification"]), "Open")
        self.assertEqual(o(CFG, ["Closed Won", "Closed Lost", "Negotiation/Review"]), "Open")

    def test_all_closed_but_mixed_follows_the_setting(self):
        from dataclasses import replace
        mixed = ["Closed Won", "Closed Lost"]
        self.assertEqual(logic.outcome_for(CFG, mixed), "Converted")
        self.assertEqual(logic.outcome_for(replace(CFG, mixed_outcome="lost"), mixed), "Lost")
        self.assertEqual(logic.outcome_for(replace(CFG, mixed_outcome="open"), mixed), "Open")

    def test_closed_won_deal_makes_the_referral_converted(self):
        z = self.world("Open", ["Closed Won"])
        self.assertEqual(refresh_outcomes(z, CFG), 1)
        self.assertEqual(self.outcome_updates(z), [{F["outcome"]: "Converted"}])

    def test_all_deals_lost_makes_it_lost(self):
        z = self.world("Open", ["Closed Lost", "Closed Lost to Competition"])
        refresh_outcomes(z, CFG)
        self.assertEqual(self.outcome_updates(z), [{F["outcome"]: "Lost"}])

    def test_a_deal_still_in_play_keeps_it_open(self):
        z = self.world("Open", ["Closed Lost", "Negotiation/Review"])
        self.assertEqual(refresh_outcomes(z, CFG), 0)
        self.assertEqual(self.outcome_updates(z), [])

    def test_reopened_deal_moves_converted_back_to_open(self):
        z = self.world("Converted", ["Negotiation/Review"])
        refresh_outcomes(z, CFG)
        self.assertEqual(self.outcome_updates(z), [{F["outcome"]: "Open"}])

    def test_no_deals_leaves_the_outcome_alone(self):
        z = self.world("Lost", [])
        self.assertEqual(refresh_outcomes(z, CFG), 0)
        self.assertEqual(z.updates, [])

    def test_unchanged_outcome_is_not_rewritten(self):
        z = self.world("Converted", ["Closed Won"])
        self.assertEqual(refresh_outcomes(z, CFG), 0)
        self.assertEqual(z.updates, [])

    def test_not_tracked_referrals_are_never_looked_at(self):
        z = FakeZoho()
        z.by_outcome = {"Not Tracked": [{"id": "R9"}]}
        self.assertEqual(refresh_outcomes(z, CFG), 0)
        self.assertEqual(z.updates, [])

    def test_one_failing_referral_does_not_stop_the_rest(self):
        z = self.world("Open", ["Closed Won"])
        z.by_outcome["Open"].insert(0, {"id": "RX"})
        orig = z.deal_ids_for_referrals
        def flaky(ids):
            if ids == ["RX"]:
                raise RuntimeError("zoho down")
            return orig(ids)
        z.deal_ids_for_referrals = flaky
        self.assertEqual(refresh_outcomes(z, CFG), 1)

    def test_new_referral_with_a_won_deal_starts_converted(self):
        z = FakeZoho()
        z.contacts = {"meera@xyz.com": {"id": "C1", "Account_Name": {"id": "A2", "name": "XYZ"}},
                      "rahul@abclegal.com": {"id": "P1", "Account_Name": {"id": "A1", "name": "ABC Legal LLP"}}}
        z.users = {"priya@firm.example": "U1"}
        z.deals = {"C1": [{"id": "D1", "Created_Time": "2026-11-22T10:00:00+05:30",
                           "Owner": {"id": "U1"}, "Stage": "Closed Won"}]}
        Processor(CFG, z, lambda text: {"referrals": [item()]}).process_message(msg(BODY))
        self.assertEqual(z.saved[0][F["outcome"]], "Converted")

    def test_new_referral_without_deals_is_open_and_outgoing_is_not_tracked(self):
        z = FakeZoho()
        z.users = {"priya@firm.example": "U1"}
        p = Processor(CFG, z, lambda text: {"referrals": [item(), item(direction="Outgoing",
                      client_email="other@xyz.com")]})
        p.process_message(msg(BODY))
        self.assertEqual(z.saved[0][F["outcome"]], "Open")
        self.assertEqual(z.saved[1][F["outcome"]], "Not Tracked")


NAMAN = "I would like to introduce Asha B (extpartner@gmail.example) of Orion Advisory for a data privacy review."


def client_only(**kw):
    base = dict(partner_name=None, partner_email=None, partner_organisation=None,
                client_name="Asha B", client_email="extpartner@gmail.example",
                client_organisation="Orion Advisory")
    base.update(kw)
    return item(**base)


class MissingPartnerTests(unittest.TestCase):
    """A client introduced by staff with no partner named is saved for a person to complete."""
    BLANK = logic.base_key("Incoming", "", "e:extpartner@gmail.example")

    def setUp(self):
        self.z = FakeZoho()
        self.z.users = {"priya@firm.example": "U1"}

    def run_one(self, items, m=None, cfg=None):
        p = Processor(cfg or CFG, self.z, lambda text: {"referrals": items})
        return p.process_message(m or msg(NAMAN))

    def test_a_client_introduced_without_a_partner_is_saved_with_the_partner_blank(self):
        res = self.run_one([client_only()])
        self.assertEqual(res[0]["status"], "saved")
        self.assertTrue(res[0]["partner_missing"])
        f = self.z.saved[0]
        self.assertEqual(f[F["client_email_u"]], "extpartner@gmail.example")
        self.assertEqual(f[F["client_contact_u"]], "Asha B")
        self.assertEqual(f[F["client_org_u"]], "Orion Advisory")
        for k in ("partner_contact", "partner_contact_u", "partner_email_u", "partner_org_u",
                  "partner_account"):
            self.assertNotIn(F[k], f)
        self.assertEqual(f[F["name"]], "Incoming | (partner not named) \u2192 Orion Advisory | Nov 2026")
        self.assertRegex(f[F["source_key"]], r"^[0-9a-f]{64}-2026-11-20$")
        owners_ok(self, f, ["U1"])                                  # the staff From person
        self.assertEqual(self.z.created_partners, [])               # no partner to create
        self.assertEqual(self.z.partner_links, [])

    def test_the_setting_turns_it_off(self):
        res = self.run_one([client_only()], cfg=Config(allow_missing_partner=False))
        self.assertEqual(res[0]["status"], "skipped")
        self.assertEqual(self.z.saved, [])

    def test_the_setting_defaults_on_and_reads_the_environment(self):
        import os
        from unittest import mock
        self.assertTrue(Config().allow_missing_partner)
        for value, expected in (("false", False), ("0", False), ("true", True), ("", True)):
            with mock.patch.dict(os.environ, {"ALLOW_MISSING_PARTNER": value}):
                self.assertEqual(Config.from_env().allow_missing_partner, expected, value)

    def test_an_outgoing_referral_still_needs_a_partner(self):
        res = self.run_one([client_only(direction="Outgoing")])
        self.assertEqual(res[0]["status"], "skipped")

    def test_no_client_is_still_skipped(self):
        res = self.run_one([client_only(client_name=None, client_email=None,
                                        client_organisation=None)])
        self.assertEqual(res[0]["status"], "skipped")
        self.assertEqual(self.z.saved, [])

    def test_the_same_client_again_without_a_partner_is_one_referral(self):
        self.z.recent[self.BLANK] = "R-blank"
        res = self.run_one([client_only()])
        self.assertEqual(res[0], {"status": "exists", "id": "R-blank"})
        self.assertEqual(self.z.saved, [])

    def test_a_referral_for_this_client_with_a_partner_already_exists(self):
        self.z.client_recent["extpartner@gmail.example"] = "R-named"
        res = self.run_one([client_only()])
        self.assertEqual(res[0], {"status": "exists", "id": "R-named"})
        self.assertEqual(self.z.saved, [])

    def test_a_matched_contact_is_used_to_find_the_existing_referral(self):
        self.z.contacts = {"extpartner@gmail.example": {"id": "C9", "Account_Name": {"id": "A9", "name": "Orion Advisory"}}}
        self.z.client_recent["C9"] = "R-named"
        res = self.run_one([client_only()])
        self.assertEqual(res[0]["id"], "R-named")

    def test_a_later_email_naming_the_partner_fills_the_blank_instead_of_adding_a_second(self):
        self.z.recent[self.BLANK] = "R-blank"
        body = BODY.replace("Client Meera Shah meera@xyz.com of XYZ Pvt Ltd.",
                            "Client Asha B extpartner@gmail.example of Orion Advisory.")
        res = self.run_one([item(client_name="Asha B", client_email="extpartner@gmail.example",
                                 client_organisation="Orion Advisory")], msg(body))
        self.assertEqual(res[0]["status"], "updated")
        self.assertEqual(res[0]["id"], "R-blank")
        self.assertEqual(self.z.saved, [])                          # no second referral
        rid, upd = self.z.updates[0]
        self.assertEqual(rid, "R-blank")
        base = logic.base_key("Incoming", "e:rahul@abclegal.com", "e:extpartner@gmail.example")
        self.assertEqual(upd[F["source_key"]], f"{base}-2026-11-20")
        self.assertEqual(upd[F["name"]], "Incoming | ABC Legal \u2192 Orion Advisory | Nov 2026")
        self.assertEqual(upd[F["partner_contact_u"]], "Rahul Sharma")
        self.assertEqual(upd[F["partner_email_u"]], "rahul@abclegal.com")
        self.assertEqual(len(self.z.created_partners), 1)           # the Referring Partner
        self.assertEqual(self.z.partner_links, [("p1", "R-blank")])

    def test_the_old_cases_are_unchanged_a_named_partner_makes_a_normal_referral(self):
        res = self.run_one([item()], msg(BODY))
        self.assertEqual(res[0]["status"], "saved")
        self.assertNotIn("partner_missing", res[0])
        self.assertEqual(len(self.z.created_partners), 1)

    def test_the_prompt_tells_the_ai_to_return_a_client_with_no_partner(self):
        from referral_agent import ai
        self.assertIn("does not say who referred them", ai.SYSTEM_PROMPT)