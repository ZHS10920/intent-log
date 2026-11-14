"""AC-19: five controlled D4 outcomes, including pair-level drift."""

import asyncio
import unittest

from domains.d4_sim import D4Sim
from intentlog.classify import classify
from intentlog.coordinator import run_once
from intentlog.log import EventLog


class ScenarioTests(unittest.TestCase):
    def run_case(self, domain, n, k, variant="C1"):
        log = EventLog(":memory:", clock=lambda: 0.0)
        events = asyncio.run(run_once(log, domain, run_id="case", n=n, k=k, variant=variant))
        return classify(events)

    def test_a_serial_compliant_no_redundancy(self):
        _, row = self.run_case(D4Sim(m=4, p=1, q=0, seed=1), n=4, k=1)
        self.assertEqual(row["redundant"], 0)

    def test_b_all_start_before_commit_means_stale(self):
        _, row = self.run_case(D4Sim(m=1, p=0, q=0, seed=1), n=4, k=4)
        self.assertEqual(row["redundant"], 3)
        self.assertEqual(row["STALE"], 3)

    def test_c_serial_repeated_intent_is_seen_violation(self):
        domain = D4Sim(m=2, p=0, q=0, seed=1, script=[(0, 0), (1, 1), (0, 0)])
        _, row = self.run_case(domain, n=3, k=1)
        self.assertGreater(row["SEEN_VIOLATED"], 0)

    def test_d_earlier_drift_can_make_later_pair_drift(self):
        domain = D4Sim(m=2, p=1, q=0.5, seed=1, script=[(0, 1), (1, 1)])
        cases, row = self.run_case(domain, n=2, k=1)
        self.assertEqual(row["DRIFT"], 1)
        self.assertEqual(cases[0]["later_seq"] > cases[0]["first_seq"], True)

    def test_e_unshared_does_not_get_other_class(self):
        _, row = self.run_case(D4Sim(m=1, p=0, q=0, seed=1), n=3, k=1, variant="C0")
        self.assertEqual(row["UNSHARED"], 2)
        self.assertEqual(sum(row[name] for name in ("STALE", "SEEN_VIOLATED", "DRIFT")), 0)


if __name__ == "__main__":
    unittest.main()
