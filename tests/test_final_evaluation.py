"""008 AC-14: final evaluation must cover the last effective publication."""

import asyncio
import unittest

from intentlog.bundle_publication import BundlePublisher
from intentlog.late_delivery import finish_after_delivery
from intentlog.local_repair import digest
from intentlog.log import EventLog


class FinalEvaluationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.log = EventLog(":memory:", clock=lambda: 0)
        self.addCleanup(self.log.close)
        self.publishers = {}
        self.initial = {}
        for owner in ("B", "C"):
            p = BundlePublisher(self.log, "run", owner, ("file",), digest("suite"), self.validate)
            self.publishers[owner] = p
            seq = p.dependency_published("v1", "stable")
            self.initial[owner] = await p.submit("initial", 0, seq, seq, {"file": digest(owner)})

    async def validate(self, files, snapshot, suite):
        return ()

    async def finish(self, evaluate):
        async def upstream():
            return "v2"

        async def unexpected_repair(job, context):
            self.fail("stable dependency fingerprint triggered repair")

        return await finish_after_delivery(
            self.publishers, upstream, lambda owner, snapshot: "stable", unexpected_repair,
            evaluate, remaining_repairs={"B": 0, "C": 0})

    async def publish_c(self, value):
        p = self.publishers["C"]
        dependency = p.dependency_version()["seq"]
        return await p.submit("submit-" + value, p.current()["seq"], self.log.latest_seq("run"),
                              dependency, {"file": digest(value)})

    def events(self, kind):
        return [event for event in self.log.read("run") if event["type"] == kind]

    async def test_old_pass_is_replaced_by_evaluation_of_new_c(self):
        entered, release = asyncio.Event(), asyncio.Event()
        inputs = []

        async def evaluate(snapshot, bundles):
            self.assertEqual(snapshot, "v2")
            self.assertFalse(self.events("run_finished"))
            inputs.append(bundles)
            if len(inputs) == 1:
                entered.set()
                await release.wait()
                self.assertEqual(bundles["C"], {"file": digest("C")})
            return ()

        run = asyncio.create_task(self.finish(evaluate))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            newer = await self.publish_c("C-new")
            self.assertEqual(newer["type"], "bundle_published")
            release.set()
            result = await asyncio.wait_for(run, 2)
        finally:
            release.set()
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)
        self.assertEqual([b["C"]["file"] for b in inputs], [digest("C"), digest("C-new")])
        self.assertTrue(all(b["B"]["file"] == digest("B") for b in inputs))
        old, new = self.events("integration_checked")
        obsolete, = self.events("integration_invalidated")
        self.assertEqual(old["payload"]["failed_checks"], [])
        self.assertEqual(old["payload"]["bundle_seqs"]["C"], self.initial["C"]["seq"])
        self.assertEqual(obsolete["payload"]["evaluation_seq"], old["seq"])
        self.assertLess(old["seq"], obsolete["seq"])
        self.assertLess(obsolete["seq"], new["seq"])
        self.assertEqual(result["payload"]["evaluation_seq"], new["seq"])
        self.assertEqual(result["payload"]["bundle_seqs"], new["payload"]["bundle_seqs"])
        self.assertEqual(result["payload"]["bundle_seqs"]["C"], newer["seq"])
        self.assertEqual(result["payload"]["status"], "complete")
        self.assertEqual(self.events("run_finished"), [result])

    async def test_completion_waits_for_validation_that_can_still_publish(self):
        checking, allow_publish, old_evaluated = (asyncio.Event() for _ in range(3))
        publisher = self.publishers["C"]

        async def suspended_check(files, snapshot, suite):
            checking.set()
            await allow_publish.wait()
            return ()

        async def evaluate(snapshot, bundles):
            if bundles["C"]["file"] == digest("C"):
                publisher.validate = suspended_check
                submissions.append(asyncio.create_task(self.publish_c("pending")))
                await checking.wait()
                old_evaluated.set()
            return ()

        submissions = []
        run = asyncio.create_task(self.finish(evaluate))
        try:
            await asyncio.wait_for(old_evaluated.wait(), 2)
            self.assertFalse(self.events("run_finished"))
            allow_publish.set()
            result = await asyncio.wait_for(run, 2)
            receipt = await submissions[0]
            self.assertEqual(result["payload"]["bundle_seqs"]["C"], receipt["seq"])
            self.assertEqual(len(self.events("integration_checked")), 2)
        finally:
            allow_publish.set()
            run.cancel()
            await asyncio.gather(run, *submissions, return_exceptions=True)

    async def test_repeated_publications_only_last_evaluation_decides_status(self):
        versions = ["C", "second", "third"]
        observed = []

        async def evaluate(snapshot, bundles):
            index = len(observed)
            observed.append(bundles["C"]["file"])
            if index + 1 < len(versions):
                await self.publish_c(versions[index + 1])
            return () if index == 1 else ("integration",)

        result = await self.finish(evaluate)
        self.assertEqual(observed, [digest(version) for version in versions])
        self.assertEqual(result["payload"]["status"], "incomplete")
        checks = self.events("integration_checked")
        self.assertEqual(result["payload"]["evaluation_seq"], checks[-1]["seq"])
        self.assertEqual([e["payload"]["evaluation_seq"] for e in self.events("integration_invalidated")],
                         [e["seq"] for e in checks[:-1]])

    async def test_confirmation_of_identical_content_keeps_evaluation_valid(self):
        async def evaluate(snapshot, bundles):
            self.assertFalse(self.events("integration_checked"))
            confirmation = await self.publish_c("C")
            self.assertEqual(confirmation["type"], "bundle_confirmed")
            return ()

        result = await self.finish(evaluate)
        self.assertEqual(result["payload"]["status"], "complete")
        self.assertEqual(result["payload"]["bundle_seqs"]["C"], self.initial["C"]["seq"])
        self.assertEqual(self.events("integration_invalidated"), [])
