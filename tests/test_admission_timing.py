"""005 AC-01–09: exact topic truth, controlled timing, bounded offline runs."""

import asyncio
import gc
import hashlib
import itertools
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from experiments.admission_timing import (
    Scenario, TimingD4, configurations, project_decisions, run_case, run_grid, summarize,
)
from intentlog.domain import RawOutput
from intentlog.log import EventLog, canonical_json


def new_log(path=":memory:"):
    ticks = itertools.count()
    return EventLog(path, clock=lambda: float(next(ticks)))


class AdmissionTimingTests(unittest.TestCase):
    def run_one(self, scenario, domain=None, run_id="case"):
        log = new_log()
        try:
            events = asyncio.run(run_case(log, run_id, scenario, domain=domain))
            return events, summarize(events)
        finally:
            log.close()

    def test_full_matrix_exposes_stale_and_seen_failure_separately(self):
        """AC-01–04: expectations are fixed independently of the implementation."""
        jobs = configurations()
        self.assertEqual(len(jobs), 13)
        self.assertEqual(len({(s.strategy, s.plan, s.behavior) for s in jobs}), 13)
        for scenario in jobs[:12]:
            with self.subTest(scenario=scenario):
                events, row = self.run_one(scenario)
                if scenario.strategy == "O":
                    duplicate = scenario.behavior == "ignore" or scenario.plan == "overlap"
                    expected = (2, 0, 2, 0, 0, int(duplicate))
                elif scenario.behavior == "ignore":
                    expected = (1, 1, 4, 3, 2, 0)
                elif scenario.strategy == "V" and scenario.plan == "overlap":
                    expected = (2, 0, 3, 1, 1, 0)
                else:
                    expected = (2, 0, 2, 0, 0, 0)
                self.assertEqual(tuple(row[k] for k in
                                       ("completed", "failed", "candidates", "rejected", "extra_attempts", "redundant")), expected)
                self.assertEqual(row["target"], 2)
                self.assertEqual(row["candidates_decided"], row["candidates"])
                self.assertEqual(events[-1]["type"], "run_finished")
                self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))

    def test_each_policy_recomputes_from_actual_snapshot(self):
        """AC-01–03: changing the context changes the compliant candidate."""
        optimistic, _ = self.run_one(Scenario("V", "overlap", "compliant"))
        serial, _ = self.run_one(Scenario("S", "overlap", "compliant"))
        for events, expected in [(optimistic, [0, 0, 1]), (serial, [0, 1])]:
            candidates = [e for e in events if e["type"] == "candidate_submitted"]
            self.assertEqual([e["payload"]["intent"]["topic_id"] for e in candidates], expected)
            for start in (e for e in events if e["type"] == "candidate_started"):
                p = start["payload"]
                visible = project_decisions(events, p["based_on_seq"])
                self.assertEqual(p["based_on_seq"], start["seq"] - 1)
                self.assertEqual(p["projection_hash"], hashlib.sha256(canonical_json(visible).encode()).hexdigest())
        self.assertEqual(summarize(serial)["candidate_projection_grew"], 0)
        self.assertEqual(summarize(optimistic)["candidate_projection_grew"], 1)

    def test_unchanged_or_disjoint_projection_does_not_force_rejection(self):
        """AC-03,05: event/version changes do not imply a topic collision."""
        events, row = self.run_one(Scenario("V", "overlap", "disjoint"))
        self.assertEqual((row["completed"], row["rejected"], row["candidate_projection_grew"]), (2, 0, 1))
        decisions = [e for e in events if e["type"] == "candidate_decided"]
        self.assertTrue(all(e["payload"]["accepted"] for e in decisions))
        serial, row = self.run_one(Scenario("V", "sequential", "compliant"))
        self.assertEqual(row["candidate_projection_grew"], 0)
        self.assertEqual(row["rejected"], 0)
        self.assertTrue(all(e["payload"]["considered_through_seq"] > e["payload"]["based_on_seq"]
                            for e in serial if e["type"] == "candidate_decided"))

    def test_decisions_and_completions_reference_current_admissions(self):
        """AC-06–07: verify history independently of reported metrics."""
        for scenario in configurations():
            events, _ = self.run_one(scenario)
            by_seq = {e["seq"]: e for e in events}
            for e in events:
                p = e["payload"]
                if e["type"] == "candidate_decided":
                    considered = project_decisions(events, p["considered_through_seq"])
                    self.assertEqual(considered, project_decisions(events, e["seq"] - 1))
                    self.assertEqual(p["projection_hash"], hashlib.sha256(canonical_json(considered).encode()).hexdigest())
                    self.assertEqual(p["accepted"], not bool(p["matched_seqs"]))
                    self.assertEqual(by_seq[p["candidate_seq"]]["payload"]["intent"], p["intent"])
                elif e["type"] == "item_completed":
                    origin = by_seq[p["origin_seq"]]
                    self.assertEqual(origin["payload"]["intent"], p["intent"])
                    self.assertEqual(p["item"], p["intent"])
                    self.assertEqual(origin["payload"]["worker_id"], p["worker_id"])
                    if scenario.strategy == "O":
                        self.assertEqual(origin["type"], "observed_committed")
                        self.assertNotIn("accepted_seq", p)
                    else:
                        self.assertTrue(origin["payload"]["accepted"])
                        self.assertEqual(p["accepted_seq"], origin["seq"])

    def test_arbiter_suspension_does_not_allow_another_admission(self):
        """AC-06: contender reaches the gate while the first oracle is suspended."""
        class HeldArbiter(TimingD4):
            async def arbitrate(self, proposal, accepted):
                self.calls += 1
                if self.calls == 1:
                    self.entered.set()
                    await self.release.wait()
                return await super().arbitrate(proposal, accepted)

        async def exercise():
            log = new_log()
            domain = HeldArbiter("compliant")
            domain.entered, domain.release = asyncio.Event(), asyncio.Event()
            task = asyncio.create_task(run_case(log, "held", Scenario("V", "overlap", "compliant"), domain=domain))
            try:
                await asyncio.wait_for(domain.entered.wait(), 1)
                await asyncio.sleep(0)
                self.assertEqual(sum(e["type"] == "candidate_submitted" for e in log.read("held")), 2)
                self.assertEqual(domain.calls, 1)
                self.assertEqual(project_decisions(log.read("held")), [])
                domain.release.set()
                events = await asyncio.wait_for(task, 1)
                self.assertEqual(summarize(events)["completed"], 2)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                log.close()
        asyncio.run(exercise())

    def test_fault_timeout_and_cancellation_preserve_incomplete_history(self):
        """AC-08: cleanup includes sibling tasks blocked on fixture barriers."""
        class Faulty(TimingD4):
            async def propose(self, *args):
                raise RuntimeError("injected")

        class Stuck(TimingD4):
            async def propose(self, *args):
                self.entered.set()
                await asyncio.Event().wait()

        async def exercise(kind, strategy):
            log = new_log()
            loop_errors = []
            asyncio.get_running_loop().set_exception_handler(lambda loop, context: loop_errors.append(context))
            domain = Faulty("compliant") if kind == "fault" else Stuck("compliant")
            domain.entered = asyncio.Event()
            task = asyncio.create_task(run_case(log, "broken", Scenario(strategy, "overlap", "compliant"),
                                                 domain=domain, timeout_s=0.05 if kind == "timeout" else 1))
            try:
                if kind == "cancel":
                    await asyncio.wait_for(domain.entered.wait(), 1)
                    task.cancel()
                expected = {"fault": RuntimeError, "timeout": asyncio.TimeoutError,
                            "cancel": asyncio.CancelledError}[kind]
                with self.assertRaises(expected):
                    await task
                gc.collect()
                await asyncio.sleep(0)
                self.assertEqual(loop_errors, [])
                events = log.read("broken")
                self.assertEqual(events[-1]["type"], "run_interrupted")
                self.assertNotIn("run_finished", [e["type"] for e in events])
                with self.assertRaises(ValueError):
                    summarize(events)
                self.assertEqual([t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()], [])
            finally:
                log.close()
        for strategy in ("O", "V", "S"):
            for kind in ("fault", "timeout", "cancel"):
                with self.subTest(kind=kind, strategy=strategy):
                    asyncio.run(exercise(kind, strategy))

    def test_no_candidate_is_a_failed_slot_not_a_random_fallback(self):
        """AC-07: empty completion/projection sets have explicit denominators."""
        class NoCandidate(TimingD4):
            async def propose(self, *args):
                return RawOutput({"intent": None}, {"prompt_tokens": 0, "completion_tokens": 0}, 0)
        events, row = self.run_one(Scenario("V", "sequential", "compliant"), NoCandidate("compliant"))
        self.assertEqual((row["completed"], row["failed"], row["candidates"], row["candidates_decided"]), (0, 2, 0, 0))
        self.assertEqual(project_decisions(events), [])
        self.assertEqual(row["redundant"], 0)
        with self.assertRaises(ValueError):
            summarize([])

    def test_replay_includes_logical_clock_and_all_26_runs_are_offline(self):
        """AC-07,09: two independent runs, metadata, and exact source hashes."""
        for scenario in configurations():
            first, row = self.run_one(scenario, run_id="one")
            second, row2 = self.run_one(scenario, run_id="two")
            self.assertEqual([{k: v for k, v in e.items() if k != "run_id"} for e in first],
                             [{k: v for k, v in e.items() if k != "run_id"} for e in second])
            self.assertEqual(row, row2)
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "grid"
            with patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")), \
                 patch("os.getenv", side_effect=AssertionError("environment reads forbidden")):
                rows = run_grid(out)
            self.assertEqual(len(rows), 26)
            self.assertEqual(len(list(out.glob("*.sqlite"))), 26)
            self.assertEqual(sum(r["control"] for r in rows), 2)
            data = json.loads((out / "results.json").read_text())
            self.assertTrue(data["replay_equal"])
            config = json.loads((out / "config.json").read_text())
            self.assertEqual(config["protocol"], "d4-admission-timing-v1")
            self.assertEqual(config["external_cost_cny"], 0)
            for name, digest in config["source_sha256"].items():
                self.assertEqual(hashlib.sha256(Path(name).read_bytes()).hexdigest(), digest)
            self.assertIn("not evidence of LLM effectiveness", (out / "summary.md").read_text())

    def test_invalid_configuration_and_existing_output_fail_before_mutation(self):
        """AC-08–09: no clobber, no silently enlarged grid."""
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "invalid"
            with self.assertRaises(ValueError):
                run_grid(out, scenarios=[Scenario("invalid", "overlap", "compliant")])
            self.assertFalse(out.exists())
            out.mkdir()
            marker = out / "keep"
            marker.write_text("untouched")
            with self.assertRaises(FileExistsError):
                run_grid(out)
            self.assertEqual(list(out.iterdir()), [marker])
            self.assertEqual(marker.read_text(), "untouched")
        for bad in (0, -1, float("nan"), float("inf")):
            log = new_log()
            try:
                with self.assertRaises(ValueError):
                    asyncio.run(run_case(log, "bad", Scenario("V", "overlap", "compliant"), timeout_s=bad))
                self.assertEqual(log.read("bad"), [])
            finally:
                log.close()

    def test_interrupted_grid_does_not_publish_a_success_table(self):
        """AC-08: retain the failed DB, do not silently skip a failed cell."""
        async def broken(*args):
            raise RuntimeError("injected")
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "broken"
            with patch.object(TimingD4, "propose", broken):
                with self.assertRaises(RuntimeError):
                    run_grid(out)
            self.assertFalse((out / "results.json").exists())
            self.assertFalse((out / "summary.md").exists())
            database = next(out.glob("*.sqlite"))
            conn = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                types = [r[0] for r in conn.execute("SELECT type FROM events ORDER BY seq")]
                self.assertEqual(types[-1], "run_interrupted")
                self.assertNotIn("run_finished", types)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
