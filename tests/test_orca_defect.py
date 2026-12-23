"""014 AC-21–23. Deterministic attribution and original-owner limits."""

import asyncio
import unittest

from examples.orca_daily.project import Rejected
from examples.orca_daily.session import project
from intentlog.bundle_publication import BundlePublisher
from intentlog.late_delivery import finish_after_delivery
from intentlog.local_repair import digest
from intentlog.log import EventLog


class Attribution(unittest.TestCase):
    def test_ac21_matrices(self):
        from examples.orca_daily.existing import classify_repair

        ok, failed = set(), {"x"}
        self.assertEqual(classify_repair([ok, failed, ok, failed], failed, failed, failed),
                         "own_defect")
        self.assertEqual(classify_repair([ok, ok, ok, failed], failed, failed, ok),
                         "combination_only")
        for groups, allowed, observed, original in [
            ([ok, failed, ok, failed], failed, failed, ok),
            ([ok, ok, ok, failed], failed, failed, failed),
            ([ok, failed, failed, failed], failed, failed, failed),
            ([failed, failed, ok, failed], failed, failed, failed),
            ([ok, failed, ok, {"y"}], {"x","y"}, {"y"}, failed),
            ([ok, failed, ok, failed], ok, failed, failed),
            ([ok, failed, ok, ok], failed, failed, failed),
            ([ok, ok, ok, ok], failed, ok, ok),
        ]:
            with self.assertRaises(Rejected):
                classify_repair(groups, allowed, observed, original)

    def test_ac22_panel_never_claims_failed_basis_passed(self):
        for kind, passed in [("own_defect", False), ("combination_only", True)]:
            rows = [
                dict(run_id="x", seq=1, type="run_started", payload=dict(roles=["B"], base="oid")),
                dict(run_id="x", seq=2, type="repair_started", payload=dict(owner="B", reason=kind)),
            ]
            state = project(rows)
            self.assertEqual(state["repairKind"], kind)
            self.assertEqual(state["basisPassed"], passed)
            self.assertEqual(state["repairs"], 1)

    def test_ac23_all_three_ledgers(self):
        from experiments.orca_existing_tests import PILOT_LIMIT
        self.assertEqual(PILOT_LIMIT, 4_240_352)


class SelfRepair(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, fix, authorize=True):
        log = EventLog(":memory:", clock=lambda: 0)
        self.addCleanup(log.close)
        first = asyncio.Event()
        bad = {"file": digest("bad")}

        async def validate(files, source, suite):
            return ["x"] if files == bad else []

        publisher = BundlePublisher(log, "run", "B", bad, digest("suite"), validate)
        dep = publisher.dependency_published("old", "old")

        async def upstream():
            await first.wait()
            return "new"

        async def submit():
            receipt = await publisher.submit("B", 0, dep, dep, bad)
            first.set()
            return receipt

        async def verify(owner, receipt, failed):
            self.assertEqual((owner, set(failed)), ("B", {"x"}))
            self.assertIsNone(publisher.current())
            return "own_defect" if authorize else None

        async def repair(job, context):
            self.assertEqual(job.owner, "B")
            self.assertEqual(context.dependency.snapshot, "new")
            self.assertEqual(context.base_bundle_seq, 0)
            return {"file": digest("fixed")} if fix else bad

        async def evaluate(snapshot, bundles):
            return []

        result = await finish_after_delivery(
            {"B": publisher}, upstream, lambda owner, source: source, repair, evaluate,
            remaining_repairs={"B": 1}, initial_work={"B": submit},
            delivery_routes={"B": {"x"}}, verify_rejection=verify,
        )
        rows = log.read("run")
        self.assertEqual(len([e for e in rows if e["type"] == "repair_started"]), int(authorize))
        self.assertEqual(result["payload"]["remaining_repairs"]["B"], int(not authorize))
        self.assertEqual(result["payload"]["status"], "complete" if fix and authorize else "incomplete")

    async def test_ac22_early_rejection_recovered(self):
        await self.exercise(True)

    async def test_ac22_second_failure_is_terminal(self):
        await self.exercise(False)

    async def test_ac22_no_proof_no_repair(self):
        await self.exercise(True, False)


class ControlledOrder(unittest.IsolatedAsyncioTestCase):
    async def test_ac23_starting_without_ledger_never_reads_before_binding(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from experiments.orca_daily_live import Round
        from experiments.orca_daily_tools import Gate
        from experiments.orca_existing_agents import ExistingRound, ExistingAdapter

        trial = ExistingRound.__new__(ExistingRound)
        trial.gate = Gate()
        trial.gate.mode = "F"
        trial.host = SimpleNamespace(run="starting")
        reads = []

        def rows():
            reads.append(trial.host.run)
            if trial.host.run == "starting":
                raise FileNotFoundError
            return [dict(type="bundle_rejected", payload=dict(owner="B"))]

        async def execute(_):
            await asyncio.sleep(0)
            trial.host.run = "bound"
            adapter = ExistingAdapter(SimpleNamespace(role="A"), ".", "A", trial.gate,
                                      lambda *a, **k: None, lambda: None, rows)
            await adapter.call("deliver", {"basis": "A", "patch": "stub"})
            self.assertTrue(trial.gate.release.is_set())

        trial.rows = rows
        with patch.object(Round, "execute", execute), patch("experiments.orca_daily_tools.Adapter.call"):
            await trial.execute()
        self.assertEqual(reads, ["bound"])


class Recheck(unittest.TestCase):
    def test_ac23_recheck_requires_identical_host_and_clean_prior_attempt(self):
        from experiments.orca_existing_tests import check_recheck
        from experiments.orca_gateway import Refused

        log = EventLog(":memory:", clock=lambda: 0)
        self.addCleanup(log.close)
        host = (45, "same")
        with self.assertRaises(Refused):
            check_recheck(log, host)
        for mode in "NF":
            log.append("pilot-" + mode, "claimed", dict(run=mode))
            log.append(mode, "existing", dict(pid=45, runtime="same"))
            if mode == "N":
                log.append(mode, "validated", dict(repair_kind=None, repaired=False))
            log.append(mode, "host_result", dict(status="complete" if mode=="N" else "interrupted"))
            log.append(mode, "cleaned", dict(complete=mode=="N"))
        check_recheck(log, host)
        with self.assertRaises(Refused):
            check_recheck(log, (45, "other"))
        log.append("pilot-F2", "claimed", dict(run="again"))
        with self.assertRaises(Refused):
            check_recheck(log, host)


class Mixed(unittest.TestCase):
    def test_ac21_mixed_failure_both_orders(self):
        from examples.orca_daily.existing import classify_repair

        old, combined = {"x"}, {"x", "y"}
        for receipt in (old, combined):
            with self.assertRaisesRegex(Rejected, "^mixed_failure$"):
                classify_repair([set(), old, set(), combined], combined, receipt, old)
        with self.assertRaisesRegex(Rejected, "^ambiguous_failure$"):
            classify_repair([set(), old, set(), combined], combined, {"z"}, old)
        state = project([
            dict(run_id="x", seq=1, type="run_started", payload=dict(roles=["B"], base="oid")),
            dict(seq=2, type="check_stopped", payload=dict(reason="mixed_failure")),
            dict(seq=3, type="run_finished", payload=dict(status="interrupted", reason="Rejected")),
        ])
        self.assertEqual((state["reason"], state["repairs"]), ("mixed_failure", 0))
