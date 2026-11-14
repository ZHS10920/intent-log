"""Spec 003 AC-02–06, AC-09: intent-first lifecycle and failure evidence."""

import asyncio
import hashlib
import unittest

from domains.d4_sim import D4Sim
from intentlog.acceptance import project_accepted_intents, run_intent_first
from intentlog.domain import RawOutput
from intentlog.log import EventLog, canonical_json


class Tick:
    def __init__(self):
        self.value = 0

    def __call__(self):
        self.value += 1
        return float(self.value)


class PlannedD4(D4Sim):
    def __init__(self, proposals, expansions=None, fail_arbiter=False):
        super().__init__(m=5, p=1, q=0, seed=12)
        self.proposals = proposals
        self.expansions = expansions or {}
        self.fail_arbiter = fail_arbiter
        self.rejection_contexts = {}

    async def propose(self, material, projection, worker_id, attempt, rejected):
        self.rejection_contexts[(int(worker_id), attempt)] = list(rejected)
        topic = self.proposals[(int(worker_id), attempt)]
        await asyncio.sleep(0)
        return RawOutput({"intent": {"topic_id": topic}}, {"prompt_tokens": 2, "completion_tokens": 1}, 0.0)

    async def expand(self, material, intent, accepted_seq, worker_id):
        topic = self.expansions.get(int(worker_id), intent["topic_id"])
        await asyncio.sleep(0)
        return RawOutput({"item": {"topic_id": topic}}, {"prompt_tokens": 2, "completion_tokens": 1}, 0.0)

    async def arbitrate(self, proposal, accepted):
        if self.fail_arbiter:
            raise RuntimeError("arbiter unavailable")
        return await super().arbitrate(proposal, accepted)


class PartialD4(PlannedD4):
    async def arbitrate(self, proposal, accepted):
        if accepted:
            return {"verdict": "partial", "matched_seqs": [accepted[0]["seq"]],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        return await super().arbitrate(proposal, accepted)


class AcceptanceTests(unittest.TestCase):
    def run_case(self, domain, n=2, k=2, run_id="r"):
        log = EventLog(":memory:", clock=Tick())
        try:
            return asyncio.run(run_intent_first(log, domain, run_id, n=n, k=k))
        finally:
            log.close()

    def test_stale_proposal_is_rechecked_and_retried_against_latest_acceptance(self):
        domain = PlannedD4({(0, 1): 0, (1, 1): 0, (1, 2): 1})
        events = self.run_case(domain)
        decisions = [event for event in events if event["type"] == "proposal_decided"]
        self.assertEqual([event["payload"]["verdict"] for event in decisions], ["different", "same", "different"])
        self.assertEqual([event["payload"]["accepted"] for event in decisions], [True, False, True])
        self.assertEqual(domain.rejection_contexts[(1, 2)][0]["intent"]["topic_id"], 0)
        accepted = project_accepted_intents(events)
        self.assertEqual([entry["intent"]["topic_id"] for entry in accepted], [0, 1])
        starts = [event for event in events if event["type"] == "proposal_started"]
        for start in starts:
            projection = project_accepted_intents(events, upto_seq=start["payload"]["based_on_seq"])
            digest = hashlib.sha256(canonical_json(projection).encode("utf-8")).hexdigest()
            self.assertEqual(start["payload"]["projection_hash"], digest)
        self.assertEqual(events[-1]["type"], "run_finished")
        self.assertEqual(events[-1]["payload"]["completed"], 2)

    def test_partial_is_accepted_and_drift_is_reported_without_repair(self):
        domain = PartialD4({(0, 1): 0, (1, 1): 1}, expansions={1: 0})
        events = self.run_case(domain, k=1)
        decisions = [event for event in events if event["type"] == "proposal_decided"]
        self.assertEqual(len(decisions), 2)
        self.assertEqual(decisions[1]["payload"]["verdict"], "partial")
        self.assertTrue(decisions[1]["payload"]["accepted"])
        judged = next(event for event in events if event["type"] == "judged")
        self.assertEqual(len(judged["payload"]["item_groups"]), 1)
        self.assertIn(True, judged["payload"]["drift_by_seq"].values())
        self.assertEqual(events[-1]["payload"]["completed"], 2)

    def test_three_rejected_attempts_leave_one_failed_slot(self):
        domain = PlannedD4({(0, 1): 0, (1, 1): 0, (1, 2): 0, (1, 3): 0})
        events = self.run_case(domain, k=1)
        self.assertEqual(len([e for e in events if e["type"] == "proposal_decided" and not e["payload"]["accepted"]]), 3)
        self.assertEqual(events[-1]["payload"]["completed"], 1)
        self.assertEqual(events[-1]["payload"]["failed"], 1)

    def test_arbiter_failure_keeps_incomplete_log_and_new_run_can_start(self):
        log = EventLog(":memory:", clock=Tick())
        with self.assertRaises(RuntimeError):
            asyncio.run(run_intent_first(log, PlannedD4({(0, 1): 0}, fail_arbiter=True), "old", n=1, k=1))
        self.assertIn("run_interrupted", [e["type"] for e in log.read("old")])
        self.assertNotIn("run_finished", [e["type"] for e in log.read("old")])
        events = asyncio.run(run_intent_first(log, PlannedD4({(0, 1): 0}), "new", n=1, k=1))
        self.assertEqual(events[0]["seq"], 1)
        log.close()

    def test_d4_same_seed_replays_same_events(self):
        def run():
            log = EventLog(":memory:", clock=Tick())
            domain = D4Sim(m=8, p=0.8, q=0.3, seed=77)
            events = asyncio.run(run_intent_first(log, domain, "r", n=6, k=2))
            log.close()
            return events

        self.assertEqual(run(), run())


if __name__ == "__main__":
    unittest.main()
