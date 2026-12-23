"""008 AC-12: deterministic single-loop publication races with frozen file refs."""

import asyncio
import hashlib
import unittest

from intentlog.log import EventLog
from intentlog.bundle_publication import BundlePublisher


def file_hash(content):
    return hashlib.sha256(content.encode()).hexdigest()


def bundle(version):
    return {name: file_hash(name + version) for name in ("client.py", "cli.py", "example.py")}


class BundlePublicationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.log = EventLog(":memory:", clock=lambda: 0)
        self.addCleanup(self.log.close)
        self.publisher = BundlePublisher(self.log, "run", "B", bundle("initial").keys(),
                                         file_hash("suite"), self.validate)
        self.v1 = self.publisher.dependency_published("a1", "query-v1")
        self.started = asyncio.Queue()
        self.resume = asyncio.Queue()

    async def validate(self, files, dependency, suite_hash):
        self.assertEqual(suite_hash, file_hash("suite"))
        if files == bundle("old"):
            await self.started.put(dependency)
            return await self.resume.get()
        return ()

    def submit(self, command, base, dependency, files):
        based_on = self.log.latest_seq("run")
        return self.publisher.submit(command, base, based_on, dependency, files)

    async def next_check(self):
        return await asyncio.wait_for(self.started.get(), timeout=2)

    async def test_recheck_pass_after_newer_bundle_cannot_overwrite_it(self):
        initial = await self.submit("initial", 0, self.v1, bundle("initial"))
        base = initial["seq"]
        old = asyncio.create_task(self.submit("old", base, self.v1, bundle("old")))
        self.assertEqual(await self.next_check(), "a1")
        v2 = self.publisher.dependency_published("a2", "query-v2")
        self.resume.put_nowait(())
        self.assertEqual(await self.next_check(), "a2")
        self.assertEqual(self.publisher.current()["seq"], base)
        newer = await self.submit("new", base, v2, bundle("new"))
        self.resume.put_nowait(())
        rejected = await old
        self.assertEqual(rejected["type"], "bundle_rejected")
        self.assertEqual(rejected["payload"]["reason"], "stale_base")
        self.assertEqual(rejected["payload"]["current_base_seq"], newer["seq"])
        self.assertEqual(self.publisher.current()["payload"]["files"], bundle("new"))
        releases = [e["payload"]["command_id"] for e in self.log.read("run")
                    if e["type"] == "bundle_published"]
        self.assertEqual(releases, ["initial", "new"])

    async def test_only_changed_dependency_rechecks_same_frozen_candidate(self):
        files = bundle("old")
        task = asyncio.create_task(self.submit("old", 0, self.v1, files))
        self.assertEqual(await self.next_check(), "a1")
        files.update(bundle("mutated-after-submit"))
        v2 = self.publisher.dependency_published("a2", "query-v2")
        self.resume.put_nowait(())
        self.assertEqual(await self.next_check(), "a2")
        self.assertIsNone(self.publisher.current())
        self.resume.put_nowait(())
        release = await task
        self.assertEqual(release["type"], "bundle_published")
        self.assertEqual(self.publisher.current()["payload"]["files"], bundle("old"))
        self.assertEqual(release["payload"]["dependency_seq"], self.v1)
        self.assertEqual(release["payload"]["validated_dependency_seq"], v2)

    async def test_failed_recheck_preserves_every_published_file(self):
        initial = await self.submit("initial", 0, self.v1, bundle("initial"))
        task = asyncio.create_task(self.submit("old", initial["seq"], self.v1, bundle("old")))
        await self.next_check()
        v2 = self.publisher.dependency_published("a2", "query-v2")
        self.resume.put_nowait(())
        self.assertEqual(await self.next_check(), "a2")
        self.resume.put_nowait(("cli-contract",))
        rejected = await task
        self.assertEqual(rejected["payload"]["reason"], "failed_checks")
        self.assertEqual(rejected["payload"]["failed_checks"], ["cli-contract"])
        self.assertEqual(rejected["payload"]["validated_dependency_seq"], v2)
        self.assertEqual(self.publisher.current(), initial)

    async def test_stale_base_wins_even_when_dependency_changes(self):
        task = asyncio.create_task(self.submit("old", 0, self.v1, bundle("old")))
        await self.next_check()
        v2 = self.publisher.dependency_published("a2", "query-v2")
        newer = await self.submit("newer", 0, v2, bundle("new"))
        self.resume.put_nowait(())
        result = await asyncio.wait_for(task, timeout=2)
        self.assertEqual(result["payload"]["reason"], "stale_base")
        self.assertEqual(self.publisher.current(), newer)
        self.assertTrue(self.started.empty())

    async def test_irrelevant_change_allows_publication_without_recheck(self):
        task = asyncio.create_task(self.submit("old", 0, self.v1, bundle("old")))
        await self.next_check()
        latest = self.publisher.dependency_published("description-only", "query-v1")
        self.resume.put_nowait(())
        release = await asyncio.wait_for(task, timeout=2)
        self.assertEqual(release["type"], "bundle_published")
        self.assertEqual(release["payload"]["validated_dependency_seq"], self.v1)
        self.assertEqual(release["payload"]["current_dependency_seq"], latest)

    async def test_recheck_allowance_exhausted_leaves_current_bundle_intact(self):
        release = await self.submit("initial", 0, self.v1, bundle("initial"))
        task = asyncio.create_task(self.publisher.submit(
            "old", release["seq"], release["seq"], self.v1, bundle("old"), max_rechecks=0))
        await self.next_check()
        self.publisher.dependency_published("a2", "query-v2")
        self.resume.put_nowait(())
        result = await asyncio.wait_for(task, timeout=2)
        self.assertEqual(result["payload"]["reason"], "recheck_limit")
        self.assertEqual(self.publisher.current(), release)

    async def test_replay_returns_original_receipt_and_equal_bundle_is_only_confirmed(self):
        args = ("initial", 0, self.v1, self.v1, bundle("initial"))
        release = await self.publisher.submit(*args)
        self.assertEqual(await self.publisher.submit(*args), release)
        self.assertEqual(self.log.latest_seq("run"), release["seq"])
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            await self.publisher.submit(*args[:-1], bundle("changed"))
        confirmation = await self.submit("confirm", release["seq"], self.v1, bundle("initial"))
        self.assertEqual(confirmation["type"], "bundle_confirmed")
        self.assertEqual(self.publisher.current(), release)

    async def test_reject_incomplete_or_foreign_file_set_before_validation(self):
        for filename in ("cli.py", "outside.py"):
            files = bundle("initial")
            if filename in files:
                del files[filename]
            else:
                files[filename] = file_hash("unexpected")
            with self.assertRaisesRegex(ValueError, "owned path"):
                await self.submit("bad", 0, self.v1, files)
        self.assertEqual(self.log.latest_seq("run"), self.v1)
