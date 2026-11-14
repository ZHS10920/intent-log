"""Spec 004 AC-01–05: revision lifecycle, latest-state arbitration, failures."""

import asyncio
import hashlib
import unittest

from domains.d4_sim import D4Sim
from intentlog.acceptance import project_accepted_intents, run_intent_revised
from intentlog.domain import RawOutput
from intentlog.log import EventLog, canonical_json


ZERO = {"prompt_tokens": 0, "completion_tokens": 0}


class PlannedRevisionD4(D4Sim):
    def __init__(self, proposals, revisions, invalid_revisions=(), failure=None):
        super().__init__(m=8, p=1, q=0, seed=27)
        self.proposals = proposals
        self.revisions = revisions
        self.invalid_revisions = set(invalid_revisions)
        self.failure = failure
        self.propose_calls = []
        self.revise_calls = []

    async def propose(self, material, projection, worker_id, attempt, rejected):
        self.propose_calls.append((worker_id, attempt))
        await asyncio.sleep(0)
        return RawOutput({"intent": {"topic_id": self.proposals[int(worker_id)]}},
                         {"prompt_tokens": 2, "completion_tokens": 1}, 0.0)

    async def revise(self, material, projection, original_intent, rejected,
                     worker_id, attempt, based_on_seq):
        self.revise_calls.append({"worker_id": worker_id, "attempt": attempt,
                                  "projection": list(projection), "original": original_intent,
                                  "rejected": list(rejected), "based_on_seq": based_on_seq})
        await asyncio.sleep(0)
        if self.failure == (int(worker_id), attempt):
            raise RuntimeError("revision unavailable")
        topic = 99 if (int(worker_id), attempt) in self.invalid_revisions else self.revisions[(int(worker_id), attempt)]
        return RawOutput({"intent": {"topic_id": topic}},
                         {"prompt_tokens": 3, "completion_tokens": 1}, 0.0)


class LatestStateD4(PlannedRevisionD4):
    def __init__(self):
        super().__init__({0: 0, 1: 0, 2: 1}, {(1, 2): 1, (1, 3): 2})
        self.first_accepted = None
        self.revision_started = None
        self.second_accepted = None

    def _events(self):
        if self.first_accepted is None:
            self.first_accepted = asyncio.Event()
            self.revision_started = asyncio.Event()
            self.second_accepted = asyncio.Event()

    async def propose(self, material, projection, worker_id, attempt, rejected):
        self._events()
        if worker_id == "1":
            await self.first_accepted.wait()
        if worker_id == "2":
            await self.revision_started.wait()
        return await super().propose(material, projection, worker_id, attempt, rejected)

    async def revise(self, material, projection, original_intent, rejected,
                     worker_id, attempt, based_on_seq):
        self._events()
        if attempt == 2:
            self.revision_started.set()
            await self.second_accepted.wait()
        return await super().revise(material, projection, original_intent, rejected,
                                    worker_id, attempt, based_on_seq)

    async def expand(self, material, intent, accepted_seq, worker_id):
        self._events()
        if worker_id == "0":
            self.first_accepted.set()
        if worker_id == "2":
            self.second_accepted.set()
        return await super().expand(material, intent, accepted_seq, worker_id)


class RevisionTests(unittest.TestCase):
    def run_case(self, domain, n=2, k=2):
        log = EventLog(":memory:")
        try:
            return asyncio.run(run_intent_revised(log, domain, "r", n=n, k=k))
        finally:
            log.close()

    def test_revision_is_rearbitrated_then_expanded(self):
        domain = PlannedRevisionD4({0: 0, 1: 0}, {(1, 2): 1})
        events = self.run_case(domain, k=1)
        self.assertEqual(len(domain.propose_calls), 2)
        self.assertEqual(domain.revise_calls[0]["original"], {"topic_id": 0})
        self.assertEqual(domain.revise_calls[0]["rejected"][0]["reason"], "same")
        self.assertEqual([e["type"] for e in events].count("revision_started"), 1)
        self.assertEqual([e["type"] for e in events].count("revision_submitted"), 1)
        decisions = [e for e in events if e["type"] == "proposal_decided"]
        self.assertEqual([(e["payload"]["verdict"], e["payload"]["accepted"]) for e in decisions],
                         [("different", True), ("same", False), ("different", True)])
        revised = next(e for e in events if e["type"] == "revision_submitted")
        accepted = next(e for e in decisions if e["payload"]["worker_id"] == "1" and e["payload"]["accepted"])
        self.assertEqual(accepted["payload"]["intent"], revised["payload"]["intent"])
        item = next(e for e in events if e["type"] == "item_completed" and e["payload"]["worker_id"] == "1")
        self.assertEqual(item["payload"]["accepted_seq"], accepted["seq"])
        self.assertEqual(item["payload"]["intent"], {"topic_id": 1})
        self.assertEqual(events[0]["payload"]["protocol"], "intent-revised-v1")
        self.assertEqual(events[-1]["payload"]["completed"], 2)
        self.assertEqual(events[-1]["payload"]["revisions"], 1)
        self.assertEqual(events[-1]["payload"]["total_usage"],
                         {"prompt_tokens": 7, "completion_tokens": 3})

    def test_revision_result_is_checked_against_newer_acceptance(self):
        domain = LatestStateD4()
        events = self.run_case(domain, n=3, k=3)
        revisions = [e for e in events if e["type"] == "revision_started"]
        self.assertEqual(len(revisions), 2)
        first = revisions[0]
        first_projection = project_accepted_intents(events, upto_seq=first["payload"]["based_on_seq"])
        digest = hashlib.sha256(canonical_json(first_projection).encode("utf-8")).hexdigest()
        self.assertEqual(first["payload"]["projection_hash"], digest)
        worker1 = [e for e in events if e["type"] == "proposal_decided"
                   and e["payload"]["worker_id"] == "1"]
        self.assertEqual([e["payload"]["verdict"] for e in worker1],
                         ["same", "same", "different"])
        self.assertLess(first["payload"]["based_on_seq"], worker1[1]["payload"]["considered_through_seq"])
        self.assertEqual(events[-1]["payload"]["completed"], 3)

    def test_invalid_revision_consumes_attempt_and_exhaustion_continues(self):
        domain = PlannedRevisionD4({0: 0, 1: 0}, {(1, 2): 0, (1, 3): 0},
                                    invalid_revisions={(1, 2)})
        events = self.run_case(domain, k=1)
        failures = [e for e in events if e["type"] == "revision_failed"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["payload"]["reason"], "validation_error")
        self.assertEqual(failures[0]["payload"]["usage"],
                         {"prompt_tokens": 3, "completion_tokens": 1})
        self.assertEqual([e["type"] for e in events].count("slot_failed"), 1)
        self.assertEqual(events[-1]["payload"]["completed"], 1)
        self.assertEqual(events[-1]["payload"]["failed"], 1)

    def test_revision_request_failure_interrupts_without_acceptance(self):
        log = EventLog(":memory:")
        try:
            domain = PlannedRevisionD4({0: 0, 1: 0}, {}, failure=(1, 2))
            with self.assertRaises(RuntimeError):
                asyncio.run(run_intent_revised(log, domain, "bad", n=2, k=1))
            kinds = [e["type"] for e in log.read("bad")]
            self.assertIn("revision_failed", kinds)
            self.assertIn("run_interrupted", kinds)
            self.assertNotIn("run_finished", kinds)
            self.assertEqual(len([e for e in log.read("bad") if e["type"] == "proposal_decided"
                                  and e["payload"]["accepted"]]), 1)
            good = PlannedRevisionD4({0: 0}, {})
            complete = asyncio.run(run_intent_revised(log, good, "new", n=1, k=1))
            self.assertEqual(complete[-1]["type"], "run_finished")
        finally:
            log.close()

    def test_d4_reviser_same_seed_replays(self):
        def run():
            domain = D4Sim(m=12, p=0.5, q=0.1, seed=59)
            ticks = iter(range(10000))
            log = EventLog(":memory:", clock=lambda: float(next(ticks)))
            try:
                return asyncio.run(run_intent_revised(log, domain, "r", n=8, k=4))
            finally:
                log.close()

        first, second = run(), run()
        self.assertEqual(first, second)
        self.assertEqual(first[-1]["type"], "run_finished")


if __name__ == "__main__":
    unittest.main()
