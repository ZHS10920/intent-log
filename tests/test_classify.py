"""AC-09 through AC-16: deterministic, event-only failure classification."""

import unittest

from intentlog.classify import classify


def event(seq, kind, payload):
    return {"run_id": "r", "seq": seq, "type": kind, "ts": float(seq), "schema_version": 1, "payload": payload}


class ClassifierTests(unittest.TestCase):
    def test_stale_seen_drift_and_unshared(self):
        base = [event(1, "run_started", {"n": 4, "k": 2, "variant": "C1", "judge_model": "fake", "judge_prompt_version": "v1"})]
        base += [
            event(2, "committed", {"worker_id": "a", "based_on_seq": 1, "intent": {"topic": "A"}, "intent_key": "A", "item": {"topic": "X"}}),
            event(3, "committed", {"worker_id": "b", "based_on_seq": 1, "intent": {"topic": "A"}, "intent_key": "A", "item": {"topic": "X"}}),
            event(4, "committed", {"worker_id": "c", "based_on_seq": 3, "intent": {"topic": "A"}, "intent_key": "A", "item": {"topic": "X"}}),
            event(5, "committed", {"worker_id": "d", "based_on_seq": 4, "intent": {"topic": "B"}, "intent_key": "B", "item": {"topic": "X"}}),
            event(6, "judged", {"item_groups": [[2, 3, 4, 5]], "intent_pairs": {"2:3": True, "2:4": True, "2:5": False}}),
            event(7, "run_finished", {"committed": 4, "failed": 0}),
        ]
        cases, row = classify(base)
        self.assertEqual([case["class"] for case in cases], ["STALE", "SEEN_VIOLATED", "DRIFT"])
        self.assertEqual([case["intent_conflict"] for case in cases], [True, True, False])
        self.assertEqual([case["key_collision"] for case in cases], [True, True, False])
        self.assertEqual(row["redundant"], 3)
        self.assertEqual([row[name] for name in ("STALE", "SEEN_VIOLATED", "DRIFT", "UNSHARED")], [1, 1, 1, 0])
        self.assertEqual(row["committed"], 4)
        self.assertEqual(row["judge_model"], "fake")
        self.assertAlmostEqual(row["intent_conflict_ratio"], 2 / 3)
        self.assertAlmostEqual(row["key_collision_ratio"], 2 / 3)
        self.assertEqual(classify(base), (cases, row))

        base[0]["payload"]["variant"] = "C0"
        cases, row = classify(base)
        self.assertEqual([case["class"] for case in cases], ["UNSHARED"] * 3)
        self.assertEqual(row["UNSHARED"], 3)

    def test_drift_is_pair_relation_not_blame(self):
        events = [
            event(1, "run_started", {"n": 2, "k": 1, "variant": "C1"}),
            event(2, "committed", {"worker_id": "a", "based_on_seq": 1, "intent": {"topic": "A"}, "intent_key": "A", "item": {"topic": "B"}}),
            event(3, "committed", {"worker_id": "b", "based_on_seq": 2, "intent": {"topic": "B"}, "intent_key": "B", "item": {"topic": "B"}}),
            event(4, "judged", {"item_groups": [[2, 3]], "intent_pairs": {"2:3": False}}),
            event(5, "run_finished", {"committed": 2, "failed": 0}),
        ]
        cases, _ = classify(events)
        self.assertEqual(cases[0]["class"], "DRIFT")
        self.assertEqual(cases[0]["first_seq"], 2)
        self.assertEqual(cases[0]["later_seq"], 3)

    def test_incomplete_run_has_no_classification(self):
        with self.assertRaises(ValueError):
            classify([event(1, "run_started", {"n": 1, "k": 1, "variant": "C1"})])


if __name__ == "__main__":
    unittest.main()
