import unittest

from referral_agent.config import Config
from referral_agent.zoho import Zoho, ZohoError

F = Config().fields
OWNER = F["owner"]


def make(rows, owners):
    """A Zoho whose coql returns `rows` and whose owner reads come from `owners`."""
    z = Zoho.__new__(Zoho)
    z.cfg = Config()
    z.queries, z.gets = [], []

    def coql(q):
        z.queries.append(q)
        return [dict(r) for r in rows]

    def request(method, path, **kw):
        z.gets.append((method, path, kw.get("params")))
        rid = path.rsplit("/", 1)[1]
        if owners.get(rid) == "fail":
            raise ZohoError("boom")
        return {"data": [{"id": rid, OWNER: owners.get(rid, [])}]}

    z.coql, z._request = coql, request
    return z


class RetryQueryTests(unittest.TestCase):
    def test_queries_leave_out_the_unsupported_multi_value_fields(self):
        z = make([], {})
        z.referrals_needing_links("2026-09-22")
        for q in z.queries:
            self.assertNotIn(F["deal"], q)
            self.assertNotIn(OWNER, q)

    def test_each_condition_is_its_own_simple_query(self):
        z = make([], {})
        z.referrals_needing_links("2026-09-22")
        self.assertEqual(len(z.queries), 7)
        for k in ("partner_contact", "client_contact", "partner_account", "client_account"):
            self.assertTrue(any(q.endswith(f"where {F[k]} is null limit 200") for q in z.queries))
        for value in ("Open", "Converted", "Lost"):
            self.assertTrue(any(f"(({F['outcome']} = '{value}') and ({F['date']} >= '2026-09-22'))" in q
                                for q in z.queries))
        for q in z.queries:
            self.assertNotIn(" or ", q)
            self.assertLessEqual(q.count("(("), 1)       # no deep nesting

    def test_without_a_cutoff_every_open_referral_is_included(self):
        z = make([], {})
        z.referrals_needing_links(None)
        self.assertTrue(any(q.endswith(f"where {F['outcome']} = 'Open' limit 200") for q in z.queries))

    def test_a_referral_found_by_several_conditions_is_returned_once(self):
        z = make([{"id": "R1"}], {"R1": [{"id": "U1"}]})
        rows = z.referrals_needing_links("2026-09-22")
        self.assertEqual([r["id"] for r in rows], ["R1"])
        self.assertEqual(len(z.gets), 1)                  # owners read once, not five times

    def test_existing_owners_are_read_from_each_record(self):
        owners = {"R1": [{"id": "U1", "name": "A"}], "R2": [{"id": "U2"}, {"id": "U3"}]}
        z = make([{"id": "R1"}, {"id": "R2"}], owners)
        rows = z.referrals_needing_links("2026-09-22")
        self.assertEqual([r[OWNER] for r in rows], [owners["R1"], owners["R2"]])
        self.assertEqual(z.gets[0], ("GET", f"{z._m}/R1", {"fields": OWNER}))

    def test_a_referral_whose_owners_cannot_be_read_is_skipped(self):
        z = make([{"id": "R1"}, {"id": "R2"}], {"R1": "fail", "R2": [{"id": "U2"}]})
        rows = z.referrals_needing_links("2026-09-22")
        self.assertEqual([r["id"] for r in rows], ["R2"])

    def test_no_owners_gives_an_empty_list(self):
        z = make([{"id": "R1"}], {})
        self.assertEqual(z.referrals_needing_links("2026-09-22")[0][OWNER], [])


    def test_a_client_is_looked_up_by_contact_and_by_unmatched_email_in_separate_queries(self):
        z = make([], {})
        self.assertIsNone(z.find_recent_referral_for_client("C9", "a@x.com", "2026-11-06"))
        self.assertEqual(len(z.queries), 2)
        self.assertIn(f"{F['client_contact']} = 'C9'", z.queries[0])
        self.assertIn(f"{F['client_email_u']} = 'a@x.com'", z.queries[1])
        for q in z.queries:
            self.assertIn(f"{F['date']} >= '2026-11-06'", q)
            self.assertNotIn(" or ", q)

    def test_a_client_with_neither_contact_nor_email_runs_no_query(self):
        z = make([], {})
        self.assertIsNone(z.find_recent_referral_for_client(None, None, "2026-11-06"))
        self.assertEqual(z.queries, [])

    def test_the_first_matching_query_wins(self):
        z = make([{"id": "R7"}], {})
        self.assertEqual(z.find_recent_referral_for_client("C9", "a@x.com", "2026-11-06"), {"id": "R7"})
        self.assertEqual(len(z.queries), 1)


if __name__ == "__main__":
    unittest.main()