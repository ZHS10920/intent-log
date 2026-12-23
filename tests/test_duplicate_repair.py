"""008 AC-10: redeliver one upstream decision during an active repair."""

import asyncio
import unittest

from intentlog.bundle_publication import BundlePublisher
from intentlog.late_delivery import finish_after_delivery
from intentlog.local_repair import digest
from intentlog.log import EventLog


class DuplicateRepairTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, arm, *, supersede=False):
        log = EventLog(":memory:", clock=lambda: 0)
        self.addCleanup(log.close)
        old = {"sdk": digest("old")}
        fixed = {"sdk": digest("fixed")}
        newer = {"sdk": digest("newer")}
        checked = []

        async def validate(files, snapshot, suite):
            checked.append((dict(files), snapshot))
            return ("contract",) if files == old and snapshot == "v2" else ()

        publisher = BundlePublisher(log, "run", "B", old, digest("suite"), validate,
                                    direct_messages=arm == "M")
        v1 = publisher.dependency_published("v1", "query-v1")
        initial = await publisher.submit("initial", 0, v1, v1, old)
        entered, release = asyncio.Event(), asyncio.Event()
        jobs = []
        allowance = 2 if supersede else 1

        async def upstream():
            return "v2"

        async def repair(job, context):
            jobs.append(job)
            self.assertEqual(job.change_seq, context.dependency.seq)
            self.assertEqual([change.seq for change in context.changes], [job.change_seq])
            self.assertEqual(context.base_bundle_seq, initial["seq"])
            self.assertEqual(context.files, old)
            entered.set()
            await release.wait()
            return fixed

        async def evaluate(snapshot, bundles):
            self.assertFalse(supersede)
            self.assertEqual(bundles, {"B": fixed})
            return ()

        def events(kind):
            return [e for e in log.read("run") if e["type"] == kind]

        run = asyncio.create_task(finish_after_delivery(
            {"B": publisher}, upstream, lambda owner, snapshot: "query-" + snapshot,
            repair, evaluate, remaining_repairs={"B": allowance}))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            cause = publisher.dependency_version()
            source = cause["payload"]["source_seq"]
            before = events("repair_started")
            self.assertEqual(len(before), 1)
            self.assertEqual(before[0]["payload"]["change_seq"], cause["seq"])
            self.assertEqual(events("late_phase_started")[0]["payload"]["remaining_repairs"], {"B": allowance})
            self.assertEqual(before[0]["payload"]["remaining_after_dispatch"], allowance - 1)
            if supersede:
                await publisher.submit("newer", initial["seq"], cause["seq"], cause["seq"], newer)
            for _ in range(3):
                duplicate = publisher.dependency_published("v2", "query-v2", source_seq=source)
                self.assertEqual(duplicate, jobs[0].change_seq)
            self.assertEqual(publisher.dependency_version(), cause)
            self.assertEqual(events("repair_started"), before)
            self.assertEqual(len(events("published_bundle_rechecked")), 1)
            if arm == "M":
                self.assertFalse(publisher.dependency_inbox)
            release.set()
            result = await asyncio.wait_for(run, 2)
        finally:
            release.set()
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(events("repair_started"), before)
        self.assertEqual(checked.count((old, "v2")), 1)
        self.assertEqual([e["payload"]["matched_change_seqs"] for e in events("checkpoint_delivered")],
                         [[cause["seq"]]])
        self.assertEqual(result["payload"]["remaining_repairs"], {"B": allowance - 1})
        self.assertEqual(result["payload"]["status"], "incomplete" if supersede else "complete")
        if supersede:
            self.assertEqual(result["payload"]["reason"], "stale_base")
        self.assertEqual(publisher.current()["payload"]["files"], newer if supersede else fixed)
        replay = await finish_after_delivery(
            {"B": publisher}, upstream, lambda owner, snapshot: "query-" + snapshot,
            repair, evaluate, remaining_repairs={"B": allowance})
        self.assertEqual(replay, result)
        self.assertEqual(log.latest_seq("run"), result["seq"])

    async def test_duplicate_during_repair_uses_one_cause_episode_and_allowance(self):
        for arm in ("L", "M"):
            with self.subTest(arm=arm):
                await self.exercise(arm)

    async def test_duplicate_does_not_refresh_a_stale_candidate_or_its_allowance(self):
        for arm in ("L", "M"):
            with self.subTest(arm=arm):
                await self.exercise(arm, supersede=True)

    async def test_source_identity_is_scoped_to_owner_and_preserves_distinct_publications(self):
        async def unused(*args):
            self.fail("registering a publication triggered validation")

        for arm in ("L", "M"):
            with self.subTest(arm=arm):
                log = EventLog(":memory:", clock=lambda: 0)
                self.addCleanup(log.close)
                b, c = (BundlePublisher(log, "run", owner, ("file",), digest("suite"), unused,
                                        direct_messages=arm == "M") for owner in ("B", "C"))
                first = log.append("run", "upstream_published", {"snapshot": "v2"})["seq"]
                original = b.dependency_published("v2", "query", source_seq=first)
                independent = c.dependency_published("v2", "schema", source_seq=first)
                self.assertNotEqual(independent, original)
                later = log.append("run", "upstream_published", {"snapshot": "v2"})["seq"]
                current = b.dependency_published("v2", "query", source_seq=later)
                self.assertNotEqual(current, original)
                self.assertEqual(b.dependency_published("v2", "query", source_seq=first), original)
                for snapshot, fingerprint in (("different", "query"), ("v2", "different")):
                    with self.assertRaises(ValueError):
                        b.dependency_published(snapshot, fingerprint, source_seq=first)
                self.assertEqual(log.latest_seq("run"), current)
                self.assertEqual(b.dependency_version()["seq"], current)
