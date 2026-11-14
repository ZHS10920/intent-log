"""AC-02, AC-04–08: lifecycle and projection at call boundaries."""

import asyncio
import hashlib
import unittest

from domains.d4_sim import D4Sim
from intentlog.coordinator import run_once
from intentlog.domain import BudgetError, ParseError, ValidationError
from intentlog.log import EventLog, canonical_json, project_intents


class Tick:
    def __init__(self):
        self.value = 0

    def __call__(self):
        self.value += 1
        return float(self.value)


class ParseFailure(D4Sim):
    def parse(self, raw):
        raise ParseError("malformed output")


class SpecificParseError(ParseError):
    pass


class SpecificParseFailure(D4Sim):
    def parse(self, raw):
        raise SpecificParseError("malformed output")


class BudgetFailure(D4Sim):
    async def generate(self, worker_input):
        raise BudgetError("local budget refused")


class ValidationFailure(D4Sim):
    def validate(self, intent, item, material):
        raise ValidationError("invalid item")


class TimeoutFailure(D4Sim):
    async def generate(self, worker_input):
        raise asyncio.TimeoutError


class JudgeFailure(D4Sim):
    async def judge_items(self, items):
        raise RuntimeError("judge unavailable")


class CoordinatorTests(unittest.TestCase):
    def test_concurrency_based_on_and_projection(self):
        async def one(variant):
            log = EventLog(":memory:", clock=Tick())
            domain = D4Sim(m=4, p=1, q=0, seed=7)
            events = await run_once(log, domain, run_id="r", n=5, k=2, variant=variant)
            return events, domain.max_active

        for variant in ("C0", "C1"):
            events, max_active = asyncio.run(one(variant))
            self.assertLessEqual(max_active, 2)
            self.assertGreater(max_active, 1)
            run_payload = events[0]["payload"]
            self.assertEqual(events[0]["type"], "run_started")
            for key in ("domain", "material_id", "material_hash", "n", "k", "variant", "worker_model", "worker_prompt_version", "projection_version", "judge_model", "judge_prompt_version"):
                self.assertIn(key, run_payload)
            starts = {e["payload"]["worker_id"]: e for e in events if e["type"] == "worker_started"}
            commits = {e["payload"]["worker_id"]: e for e in events if e["type"] == "committed"}
            self.assertEqual(len(starts), 5)
            self.assertEqual(len(commits), 5)
            self.assertTrue(any(start["payload"]["based_on_seq"] >= min(e["seq"] for e in commits.values()) for start in starts.values()))
            for worker_id, start in starts.items():
                self.assertEqual(start["payload"]["based_on_seq"], start["seq"] - 1)
                self.assertEqual(start["payload"]["based_on_seq"], commits[worker_id]["payload"]["based_on_seq"])
                earlier = [e for e in events if e["seq"] <= start["payload"]["based_on_seq"]]
                projection = project_intents(earlier) if variant == "C1" else []
                expected_hash = hashlib.sha256(canonical_json(projection).encode("utf-8")).hexdigest()
                self.assertEqual(start["payload"]["projection_hash"], expected_hash)
            self.assertEqual(events[-2]["type"], "judged")
            self.assertEqual(events[-1]["type"], "run_finished")

    def test_worker_failures_continue_without_retry(self):
        for domain_class, reason in (
            (ParseFailure, "parse_error"), (SpecificParseFailure, "parse_error"),
            (ValidationFailure, "validation_error"),
            (TimeoutFailure, "timeout"), (BudgetFailure, "budget_refused"),
        ):
            log = EventLog(":memory:", clock=Tick())
            domain = domain_class(m=2, p=1, q=0, seed=1)
            events = asyncio.run(run_once(log, domain, run_id="fail", n=3, k=2, variant="C1"))
            failures = [e for e in events if e["type"] == "worker_failed"]
            self.assertEqual(len(failures), 3)
            self.assertEqual({e["payload"]["reason"] for e in failures}, {reason})
            self.assertEqual(events[-1]["payload"]["failed"], 3)
            self.assertEqual(events[-1]["payload"]["committed"], 0)

    def test_judge_failure_preserves_incomplete_run(self):
        log = EventLog(":memory:", clock=Tick())
        domain = JudgeFailure(m=2, p=1, q=0, seed=1)
        with self.assertRaises(RuntimeError):
            asyncio.run(run_once(log, domain, run_id="old", n=2, k=1, variant="C1"))
        self.assertNotIn("run_finished", [e["type"] for e in log.read("old")])
        self.assertEqual(len([e for e in log.read("old") if e["type"] == "committed"]), 2)
        normal = D4Sim(m=2, p=1, q=0, seed=1)
        events = asyncio.run(run_once(log, normal, run_id="new", n=2, k=1, variant="C1"))
        self.assertEqual(events[0]["seq"], 1)
        self.assertEqual(events[-1]["type"], "run_finished")


if __name__ == "__main__":
    unittest.main()
