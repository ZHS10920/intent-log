"""012 AC-02–07: decisions are independent of commit arrival order."""
import asyncio
from pathlib import Path
import tempfile
import unittest

from intentlog.bundle_publication import BundlePublisher
from intentlog.late_delivery import finish_after_delivery
from intentlog.log import EventLog


class OrderTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, timing, *, broken=False, compatible=False, budget=1, stale=False):
        log = EventLog(':memory:', clock=lambda: 0)
        self.addCleanup(log.close)
        old = {'file': '1'*64}
        fixed = {'file': '2'*64}
        first, switched, c_ready, repairing = [asyncio.Event() for _ in range(4)]
        calls = []

        async def check(files, snapshot, suite):
            if suite == 'C':
                return []
            if timing == 'during' and snapshot == 'v1' and not first.is_set():
                first.set()
                await switched.wait()
            calls.append((snapshot, files['file']))
            return ['query'] if broken or (files == old and snapshot == 'v2' and not compatible) else []

        pubs = {o: BundlePublisher(log, 'run', o, old, o, check) for o in 'BC'}
        deps = {o:p.dependency_published('v1', 'v1' if o=='B' else 'same') for o,p in pubs.items()}

        def fingerprint(owner, snapshot):
            switched.set()
            return snapshot if owner == 'B' else 'same'

        async def upstream():
            if timing != 'before':
                await first.wait()
            return 'v2'

        async def submit(owner):
            if owner == 'B' and timing == 'before':
                await switched.wait()
            if owner == 'C' and not (broken or compatible or not budget or stale):
                await repairing.wait()
            r = await pubs[owner].submit(owner, 0, deps[owner], deps[owner], old)
            if stale and owner == 'B':
                await pubs[owner].submit('second', 0, deps[owner], deps[owner], old)
            (first if owner == 'B' else c_ready).set()
            return r

        async def repair(job, context):
            self.assertEqual(job.owner, 'B')
            self.assertEqual(context.files, old)
            self.assertEqual(context.dependency.snapshot, 'v2')
            self.assertEqual(context.base_bundle_seq == 0, timing != 'after')
            repairing.set()
            await c_ready.wait()
            return fixed

        async def evaluate(snapshot, bundles):
            self.assertEqual(snapshot, 'v2')
            self.assertEqual(bundles['B'], old if compatible else fixed)
            return []

        end = await asyncio.wait_for(finish_after_delivery(
            pubs, upstream, fingerprint, repair, evaluate,
            remaining_repairs={'B':budget, 'C':0}, initial_work={o:lambda o=o:submit(o) for o in pubs},
            delivery_routes={'B':{'query'}}), 3)
        events = log.read('run')
        self.assertEqual(events[-1], end)
        self.assertEqual(end['payload']['status'], 'incomplete' if broken or not budget or stale else 'complete')
        self.assertFalse(any(e['type']=='checkpoint_delivered' for e in events))
        repairs = [e for e in events if e['type']=='repair_started']
        self.assertEqual(len(repairs), int(not (broken or compatible or not budget or stale)))
        if repairs:
            self.assertEqual(end['payload']['remaining_repairs']['B'], 0)
            self.assertLess(repairs[0]['seq'], pubs['C'].current()['seq'])
            self.assertLess(pubs['C'].current()['seq'], pubs['B'].current()['seq'])
            self.assertIn(('v1',old['file']), calls)
            if timing != 'after':
                self.assertFalse(any(e['type']=='bundle_published' and e['payload']['command_id']=='B'
                                     for e in events))
                self.assertEqual(pubs['B'].current()['payload']['base_bundle_seq'], 0)

    async def test_timings(self):
        for timing in ('after','before','during'):
            with self.subTest(timing=timing):
                await self.exercise(timing)

    async def test_no_false_repair(self):
        await self.exercise('before', stale=True)
        await self.exercise('before', broken=True)
        await self.exercise('before', budget=0)
        for timing in ('before','after'):
            await self.exercise(timing, compatible=True)

    async def test_unexpected_source_during_final_check_invalidates_success(self):
        log = EventLog(':memory:')
        self.addCleanup(log.close)
        files = {'file':'1'*64}

        async def valid(*args):
            return []

        pub = BundlePublisher(log,'run','B',files,'suite',valid)
        dep = pub.dependency_published('v1','same')
        await pub.submit('first',0,dep,dep,files)

        async def upstream():
            return 'v2'

        async def evaluation(*args):
            log.append('run','upstream_published',{'snapshot':'outside-scope'})
            return []

        end = await finish_after_delivery({'B':pub},upstream,lambda *_:'same',None,
                                          evaluation,remaining_repairs={'B':0},delivery_routes={})
        self.assertEqual(end['payload']['status'],'incomplete')
        self.assertEqual(log.read('run')[-2]['type'],'integration_invalidated')
