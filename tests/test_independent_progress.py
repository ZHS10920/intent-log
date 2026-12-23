"""008 AC-11. Independent initial work must publish during another owner's repair."""

import asyncio
import unittest
from dataclasses import replace

from intentlog.bundle_publication import BundlePublisher
from intentlog.checkpoints import CheckpointHost
from intentlog.late_delivery import finish_after_delivery
from intentlog.local_repair import digest
from intentlog.log import EventLog


async def capture(context):
    return context


class IndependentProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_c_publishes_while_b_repair_is_suspended(self):
        for arm in ("L", "M"):
            with self.subTest(arm=arm):
                await self.exercise(arm)

    async def test_rejected_c_submission_drains_suspended_repair(self):
        await self.exercise("L", reject_c=True)

    async def exercise(self, arm, reject_c=False):
        log = EventLog(":memory:", clock=lambda: 0)
        self.addCleanup(log.close)
        b_old = {"sdk": digest("status"), "cli": digest("cli"), "example": digest("example")}
        b_fixed = dict(b_old, sdk=digest("state"))
        c_initial = {"format": digest("draft")}
        c_done = {"format": digest("finished")}

        async def validate_b(files, dependency, suite):
            return ("sdk-contract",) if dependency == "v2" and files != b_fixed else ()

        async def validate_c(files, dependency, suite):
            return () if files == c_done and not reject_c else ("format",)

        def fingerprint(owner, snapshot):
            return snapshot if owner == "B" else "schema"

        publishers = {}
        for owner, files, check in (("B", b_old, validate_b), ("C", c_initial, validate_c)):
            publisher = BundlePublisher(log, "run", owner, files, digest(owner), check,
                                        direct_messages=(arm == "M"))
            publisher.dependency_published("v1", fingerprint(owner, "v1"))
            publishers[owner] = publisher
        initial_b = CheckpointHost(publishers["B"], b_old, base_bundle_seq=0)
        original = await initial_b.submit("initial", await initial_b.model_step(capture))
        del initial_b
        c_host = CheckpointHost(publishers["C"], c_initial, base_bundle_seq=0)
        c_ready, repairing, c_published, release_b = (asyncio.Event() for _ in range(4))
        b_exited = asyncio.Event()

        async def upstream():
            await c_ready.wait()
            return "v2"

        async def repair(job, context):
            self.assertEqual(job.owner, "B")
            self.assertEqual(context.dependency.snapshot, "v2")
            repairing.set()
            try:
                await release_b.wait()
            finally:
                b_exited.set()
            return b_fixed

        async def initial_c():
            async def edit(context):
                c_ready.set()
                await repairing.wait()
                return replace(context, files=c_done)

            candidate = await c_host.model_step(edit)
            receipt = await c_host.submit("initial", candidate)
            if receipt["type"] == "bundle_published":
                c_published.set()
            return receipt

        evaluated = []

        async def evaluate(snapshot, bundles):
            evaluated.append((snapshot, dict(bundles)))
            return ()

        run = asyncio.create_task(finish_after_delivery(
            publishers, upstream, fingerprint, repair, evaluate,
            remaining_repairs={"B": 1, "C": 0}, initial_work={"C": initial_c}))
        try:
            if reject_c:
                result = await asyncio.wait_for(run, 2)
                self.assertEqual(result["payload"]["status"], "incomplete")
                self.assertEqual(result["payload"]["reason"], "failed_checks")
                self.assertTrue(b_exited.is_set())
                self.assertFalse(release_b.is_set())
                self.assertFalse(c_published.is_set())
                self.assertEqual(evaluated, [])
                self.assertEqual(publishers["B"].current(), original)
                self.assertEqual(log.read("run")[-1], result)
                return
            await asyncio.wait_for(c_published.wait(), 2)
            self.assertTrue(repairing.is_set())
            self.assertFalse(b_exited.is_set())
            self.assertFalse(run.done())
            self.assertEqual(evaluated, [])
            self.assertEqual(publishers["B"].current(), original)
            c_release = publishers["C"].current()
            self.assertEqual(c_release["payload"]["files"], c_done)
            self.assertEqual(c_release["payload"]["base_bundle_seq"], 0)
            self.assertNotEqual(c_release["payload"]["dependency_seq"],
                                c_release["payload"]["validated_dependency_seq"])
            release_b.set()
            result = await asyncio.wait_for(run, 2)
        finally:
            release_b.set()
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)
        b_release = publishers["B"].current()
        self.assertEqual(result["payload"]["status"], "complete")
        self.assertEqual(evaluated, [("v2", {"B": b_fixed, "C": c_done})])
        events = log.read("run")
        repairs = [e for e in events if e["type"] == "repair_started"]
        self.assertEqual([e["payload"]["owner"] for e in repairs], ["B"])
        self.assertLess(repairs[0]["seq"], c_release["seq"])
        self.assertLess(c_release["seq"], b_release["seq"])
        evaluation = next(e for e in events if e["type"] == "integration_checked")
        versions = {"B": b_release["seq"], "C": c_release["seq"]}
        self.assertLess(b_release["seq"], evaluation["seq"])
        self.assertLess(evaluation["seq"], result["seq"])
        self.assertEqual(evaluation["payload"]["bundle_seqs"], versions)
        self.assertEqual(result["payload"]["bundle_seqs"], versions)
