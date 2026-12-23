"""008 AC-07/09/21: a published bundle outlives its initial worker session."""

import unittest
import weakref

from intentlog.bundle_publication import BundlePublisher
from intentlog.checkpoints import CheckpointHost
from intentlog.local_repair import digest
from intentlog.log import EventLog


async def capture(context):
    return context


class LateDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, compatible, arm):
        from intentlog.late_delivery import finish_after_delivery

        log = EventLog(":memory:", clock=lambda: 0)
        self.addCleanup(log.close)
        calls, wakes, evaluations = [], [], []
        original = {"sdk": digest("compatible" if compatible else "status"),
                    "cli": digest("cli"), "example": digest("example")}
        fixed = dict(original, sdk=digest("state"))
        c_files = {"format": digest("format")}

        def fingerprint(owner, snapshot):
            return snapshot if owner == "B" else "response-schema"

        async def check_b(files, snapshot, suite):
            calls.append(("B", dict(files), snapshot))
            if snapshot == "v2" and files["sdk"] == digest("status"):
                return ("sdk-query",)
            return ()

        async def check_c(files, snapshot, suite):
            calls.append(("C", dict(files), snapshot))
            return ()

        publishers, initial, sessions = {}, {}, []
        for owner, files, check in (("B", original, check_b), ("C", c_files, check_c)):
            publisher = BundlePublisher(log, "run", owner, files, digest(owner), check,
                                        direct_messages=(arm == "M"))
            publishers[owner] = publisher
            publisher.dependency_published("v1", fingerprint(owner, "v1"))
            session = CheckpointHost(publisher, files, base_bundle_seq=0)
            sessions.append(weakref.ref(session))
            context = await session.model_step(capture)
            initial[owner] = await session.submit("initial", context)
            del session, context

        async def next_publication():
            self.assertTrue(all(ref() is None for ref in sessions))
            return "v2"

        async def repair(job, context):
            wakes.append(job.owner)
            self.assertEqual(job.owner, "B")
            self.assertEqual(job.failed_checks, ("sdk-query",))
            self.assertEqual(job.allowed_paths, frozenset(original))
            self.assertEqual(job.remaining_repairs, 1)
            self.assertEqual(context.base_bundle_seq, initial["B"]["seq"])
            self.assertEqual(context.dependency.snapshot, "v2")
            self.assertEqual([change.snapshot for change in context.changes], ["v2"])
            self.assertEqual(context.files, original)
            return fixed

        async def evaluate(snapshot, bundles):
            evaluations.append(snapshot)
            expected = original if compatible else fixed
            return () if snapshot == "v2" and bundles == {"B": expected, "C": c_files} else ("integration",)

        result = await finish_after_delivery(publishers, next_publication, fingerprint, repair,
                                             evaluate, remaining_repairs={"B": 1, "C": 1})
        self.assertEqual(result["type"], "run_finished")
        self.assertEqual(result["payload"]["status"], "complete")
        self.assertEqual(evaluations, ["v2"])
        self.assertEqual(wakes, [] if compatible else ["B"])
        self.assertEqual(calls.count(("B", original, "v2")), 1)
        self.assertFalse(any(owner == "C" and dep == "v2" for owner, files, dep in calls))
        self.assertEqual(publishers["C"].current(), initial["C"])
        current = publishers["B"].current()
        self.assertEqual(result["payload"]["bundle_seqs"]["B"], current["seq"])
        if compatible:
            self.assertEqual(current, initial["B"])
        else:
            self.assertEqual(calls.count(("B", fixed, "v2")), 1)
            self.assertEqual(current["payload"]["files"], fixed)
            self.assertEqual(current["payload"]["base_bundle_seq"], initial["B"]["seq"])
        events = log.read("run")
        self.assertEqual([e["payload"]["owner"] for e in events if e["type"] == "repair_started"], wakes)
        self.assertEqual(events[-1], result)
        by_seq = {event["seq"]: event for event in events}
        checks = [event["payload"] for event in events if event["type"] == "published_bundle_rechecked"]
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0]["bundle_seq"], initial["B"]["seq"])
        self.assertEqual(checks[0]["failed_checks"], [] if compatible else ["sdk-query"])
        evaluation = by_seq[result["payload"]["evaluation_seq"]]["payload"]
        self.assertEqual(evaluation["bundle_seqs"], result["payload"]["bundle_seqs"])
        dep = by_seq[checks[0]["dependency_seq"]]["payload"]
        self.assertEqual(dep["source_seq"], evaluation["source_seq"])
        self.assertEqual(by_seq[evaluation["source_seq"]]["payload"]["snapshot"], "v2")
        if compatible:
            self.assertFalse(any(e["type"] == "checkpoint_delivered" and
                                 checks[0]["dependency_seq"] in e["payload"]["matched_change_seqs"]
                                 for e in events))
        again = await finish_after_delivery(publishers, next_publication, fingerprint, repair,
                                            evaluate, remaining_repairs={"B": 1, "C": 1})
        self.assertEqual(again, result)
        self.assertEqual(log.read("run"), events)

    async def test_failed_recheck_reopens_only_b_once(self):
        for arm in ("L", "M"):
            with self.subTest(arm=arm):
                await self.exercise(False, arm)

    async def test_passed_recheck_keeps_original_without_reopening_any_session(self):
        for arm in ("L", "M"):
            with self.subTest(arm=arm):
                await self.exercise(True, arm)

    async def test_unresolved_recheck_or_rejected_repair_cannot_complete_run(self):
        from intentlog.late_delivery import finish_after_delivery

        for allowance in (0, 1):
            with self.subTest(allowance=allowance):
                log = EventLog(":memory:", clock=lambda: 0)
                self.addCleanup(log.close)

                async def validate(files, snapshot, suite):
                    return ("incompatible",) if snapshot == "v2" else ()

                async def upstream():
                    return "v2"

                attempts = []

                async def still_broken(job, context):
                    attempts.append(job.owner)
                    return context.files

                async def unexpected_evaluation(snapshot, bundles):
                    self.fail("integration ran with an unresolved failed check")

                files = {"sdk": digest("old")}
                publisher = BundlePublisher(log, "run", "B", files, digest("suite"), validate)
                v1 = publisher.dependency_published("v1", "v1")
                original = await publisher.submit("initial", 0, v1, v1, files)
                finished = await finish_after_delivery(
                    {"B": publisher}, upstream, lambda owner, snapshot: snapshot,
                    still_broken, unexpected_evaluation, remaining_repairs={"B": allowance})
                self.assertEqual(finished["payload"]["status"], "incomplete")
                self.assertEqual(finished["payload"]["reason"], "failed_checks" if allowance else "repair_exhausted")
                self.assertEqual(attempts, ["B"] if allowance else [])
                self.assertEqual(publisher.current(), original)
