"""008 AC-05/06: host checkpoints with deterministic tool and model steps."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from intentlog.bundle_publication import BundlePublisher
from intentlog.checkpoints import CheckpointHost
from intentlog.local_repair import digest
from intentlog.log import EventLog


async def capture(context):
    return context


class CheckpointTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.snapshots = Path(directory.name)
        for version, parameter in (("v1", "status"), ("v2", "state")):
            (self.snapshots / version).write_text(parameter)
        self.draft = {path: digest(path) for path in ("sdk", "cli", "example")}

    def start(self, arm, validate=None):
        async def passes(files, dependency, suite):
            return ()

        self.log = EventLog(":memory:", clock=lambda: 0)
        self.addCleanup(self.log.close)
        self.publisher = BundlePublisher(self.log, "run", "B", self.draft, digest("suite"),
                                         validate or passes, direct_messages=(arm == "M"))
        self.v1 = self.publisher.dependency_published("v1", "status")
        self.host = CheckpointHost(self.publisher, self.draft, base_bundle_seq=0)

    async def test_publication_during_test_preserves_v1_and_delivers_v2_once(self):
        for arm in ("L", "M"):
            with self.subTest(arm=arm):
                self.start(arm)
                await self.host.model_step(capture)
                entered, finish = asyncio.Event(), asyncio.Event()

                async def check(context):
                    entered.set()
                    await finish.wait()
                    parameter = (self.snapshots / context.dependency.snapshot).read_text()
                    self.assertEqual(parameter, "status")
                    return ()

                running = asyncio.create_task(self.host.run_test("public-suite", check))
                await asyncio.wait_for(entered.wait(), 2)
                v2 = self.publisher.dependency_published("v2", "state")
                finish.set()
                await asyncio.wait_for(running, 2)
                at_tool_end = self.log.read("run")[-1]
                self.assertEqual(at_tool_end["type"], "checkpoint_delivered")
                self.assertEqual(at_tool_end["payload"]["matched_change_seqs"], [v2])
                received = await self.host.model_step(capture)
                self.assertEqual(received.files, self.draft)
                self.assertEqual(received.test_result.dependency.seq, self.v1)
                self.assertEqual(received.test_result.failed_checks, ())
                self.assertEqual(received.test_result.bundle_hash, digest(self.draft))
                self.assertEqual(received.dependency.seq, v2)
                self.assertEqual([change.seq for change in received.changes], [v2])
                again = await self.host.model_step(capture)
                self.assertEqual(again.changes, ())
                deliveries = [e["payload"] for e in self.log.read("run")
                              if e["type"] == "checkpoint_delivered"]
                self.assertEqual(sum(v2 in p["matched_change_seqs"] for p in deliveries), 1)
                self.assertEqual(deliveries[-1]["context_hash"], received.context_hash())

    async def test_gap_after_tool_before_request_and_failed_assembly(self):
        async def passes(context):
            return ()

        for arm in ("L", "M"):
            with self.subTest(arm=arm):
                self.start(arm)
                await self.host.model_step(capture)
                await self.host.run_test("suite", passes)
                v2 = self.publisher.dependency_published("v2", "state")
                with patch.object(self.host, "_assemble", side_effect=ValueError("assembly failed")):
                    with self.assertRaisesRegex(ValueError, "assembly failed"):
                        await self.host.model_step(capture)
                records = self.log.read("run")
                self.assertIn(v2, records[-1]["payload"]["matched_change_seqs"])
                self.assertEqual(records[-1]["type"], "checkpoint_scanned")
                self.assertFalse(any(e["type"] == "checkpoint_delivered"
                                     and v2 in e["payload"]["matched_change_seqs"] for e in records))
                context = await self.host.model_step(capture)
                self.assertEqual([change.seq for change in context.changes], [v2])
                self.assertEqual(context.test_result.dependency.seq, self.v1)
                self.assertEqual((await self.host.model_step(capture)).changes, ())

    async def test_log_filters_other_owners_and_unrelated_fingerprints(self):
        self.start("L")
        await self.host.model_step(capture)
        self.log.append("run", "bundle_dependency",
                        {"owner": "C", "snapshot": "other", "fingerprint": "x"})
        self.publisher.dependency_published("description-only", "status")
        v2 = self.publisher.dependency_published("v2", "state")
        received = await self.host.model_step(capture)
        self.assertEqual([c.seq for c in received.changes], [v2])
        records = self.log.read("run")
        scans = [e["payload"] for e in records if e["type"] == "checkpoint_scanned"]
        self.assertEqual(scans[-1]["matched_change_seqs"], [v2])
        self.assertEqual(scans[-1]["from_seq"], scans[0]["scanned_through_seq"])
        self.assertEqual(scans[-1]["scanned_through_seq"], v2)
        await self.host.model_step(capture)
        await self.host.model_step(capture)
        self.assertEqual(records, self.log.read("run"))

    async def test_message_delivery_does_not_consume_audit_log(self):
        self.start("M")
        statements = []
        self.log.connection.set_trace_callback(statements.append)
        with patch.object(self.log, "read", side_effect=AssertionError("read audit log")):
            await self.host.model_step(capture)
            v2 = self.publisher.dependency_published("v2", "state")
            context = await self.host.model_step(capture)
            self.assertEqual([c.seq for c in context.changes], [v2])
        reads = [s for s in statements if s.startswith("SELECT")]
        self.assertTrue(all("MAX(seq)" in s for s in reads), reads)

    async def test_inflight_request_keeps_candidate_basis_for_ac12(self):
        for arm in ("L", "M"):
            for compatible in (True, False):
                with self.subTest(arm=arm, compatible=compatible):
                    validated = []

                    async def validate(files, dependency, suite):
                        validated.append((dict(files), dependency))
                        return () if compatible else ("client-contract",)

                    self.start(arm, validate)
                    entered, finish = asyncio.Event(), asyncio.Event()

                    async def decide(context):
                        entered.set()
                        await finish.wait()
                        return context

                    task = asyncio.create_task(self.host.model_step(decide))
                    await asyncio.wait_for(entered.wait(), 2)
                    v2 = self.publisher.dependency_published("v2", "state")
                    self.host.draft["cli"] = digest("unsubmitted later edit")
                    finish.set()
                    old = await task
                    refreshed = await self.host.model_step(capture)
                    self.assertEqual(refreshed.dependency.seq, v2)
                    self.assertEqual(refreshed.files["cli"], self.host.draft["cli"])
                    self.assertEqual(old.files, self.draft)
                    receipt = await self.host.submit("old", old)
                    self.assertEqual(validated, [(self.draft, "v2")])
                    self.assertEqual(receipt["payload"]["based_on_seq"], old.based_on_seq)
                    self.assertEqual(receipt["payload"]["dependency_seq"], self.v1)
                    self.assertEqual(receipt["payload"]["validated_dependency_seq"], v2)
                    self.assertEqual(receipt["type"], "bundle_published" if compatible else "bundle_rejected")
