import asyncio
import unittest

from intentlog.bundle_publication import BundlePublisher
from intentlog.log import EventLog
from intentlog.local_repair import digest
from intentlog.late_delivery import finish_after_delivery


class UpstreamHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, mode):
        from intentlog.handoff import UpstreamHandoff, Candidate
        log = EventLog(':memory:')
        self.addCleanup(log.close)
        owners = {}
        originals = {}
        async def build(base, files):
            self.assertEqual(base, 'U2')
            if mode == 'build': raise ValueError('invalid patch')
            if mode == 'race':
                log.append('r','upstream_published',{'snapshot':'intervening'})
            return 'U3'
        async def edit(job):
            if mode == 'success':
                for publisher in owners.values():
                    before=publisher.dependency_version()
                    self.assertEqual(publisher.dependency_published('U2','U2',source_seq=job.source_seq), before['seq'])
            if mode == 'timeout': await asyncio.Event().wait()
            if mode == 'patch': raise ValueError('patch did not apply')
            if mode == 'cancel': raise asyncio.CancelledError()
            return Candidate('consumer' if mode=='actor' else 'up',
                             0 if mode=='stale' else job.source_seq,
                             {'other' if mode=='path' else 'lower':digest('fixed')})
        for owner in ('complex','scalar'):
            async def check(files, snapshot, suite, owner=owner):
                if owner=='complex' and (snapshot=='U2' or mode=='still_bad' and snapshot=='U3'):
                    return ['abi']
                return []
            p=BundlePublisher(log,'r',owner,[owner],owner,check)
            owners[owner]=p
            dep=p.dependency_published('U1','U1')
            originals[owner]=(await p.submit('first',0,dep,dep,{owner:digest(owner)}))['seq']
        async def update(): return 'U2'
        async def never(*args): self.fail('downstream editor invoked')
        async def evaluate(snapshot, bundles):
            self.assertEqual(snapshot,'U3')
            if mode=='evaluation_race':
                log.append('r','upstream_published',{'snapshot':'intervening'})
            return ['integration'] if mode=='integration' else []
        handoff=UpstreamHandoff('up',frozenset({'lower'}),{} if mode=='unmapped' else
                               {('complex','abi'):'up',('scalar','abi'):'up'},edit,build,timeout_s=0.02 if mode=='timeout' else 60)
        async def run():
            return await finish_after_delivery(owners,update,lambda owner,s:s,never,evaluate,
                      remaining_repairs={'complex':0,'scalar':0,'up':int(mode!='budget')},handoff=handoff)
        if mode=='cancel':
            with self.assertRaises(asyncio.CancelledError): await run()
            self.assertNotEqual(log.read('r')[-1]['payload']['status'],'complete')
            return
        result=await run()
        events=log.read('r')
        def select(kind):return [e for e in events if e['type']==kind]
        self.assertEqual(result['payload']['bundle_seqs'], originals)
        self.assertEqual(len(select('bundle_published')),2)
        repaired=[e for e in select('upstream_published') if e['payload']['snapshot']=='U3']
        self.assertEqual(len(repaired),int(mode in ('success','integration','still_bad','evaluation_race')))
        self.assertEqual(result['payload']['status'],'complete' if mode=='success' else 'incomplete')
        if mode=='success':
            checks=select('published_bundle_rechecked')
            self.assertEqual([e['payload']['failed_checks'] for e in checks],[['abi'],[],[],[]])
            request,=select('repair_transferred')
            self.assertGreater(request['seq'],checks[1]['seq'])
            self.assertEqual(request['payload']['recheck_seq'],checks[0]['seq'])
            self.assertEqual(len(select('handoff_resolved')),1)
        self.assertEqual(await run(),result)
        self.assertEqual(log.read('r'),events)

    async def test_original_deliveries_survive(self):
        await self.exercise('success')

    async def test_fail_closed(self):
        for mode in ('actor','path','stale','race','unmapped','budget','build','still_bad',
                     'integration','evaluation_race','patch','timeout','cancel'):
            with self.subTest(mode=mode): await self.exercise(mode)

    async def test_replayed_upstream_submission_is_idempotent(self):
        from intentlog.handoff import UpstreamHandoff, Candidate, Transfer, HandoffRejected
        log = EventLog(':memory:')
        self.addCleanup(log.close)
        source = log.append('r','upstream_published',{'snapshot':'U2'})
        builds = []
        async def build(base, files):
            builds.append(base)
            return 'U3'
        handler = UpstreamHandoff('up',frozenset({'lower'}),{},None,build)
        job = Transfer(source['seq'],'U2',10,4,'complex',('abi',))
        async def submit(ref):
            candidate = Candidate('up',source['seq'],{'lower':digest(ref)})
            return await handler.publish(log,'r',job,candidate,'one',lambda: True)
        first = await submit('fix')
        self.assertEqual(first,await submit('fix'))
        with self.assertRaises(HandoffRejected):
            await submit('different')
        self.assertEqual(builds,['U2'])
