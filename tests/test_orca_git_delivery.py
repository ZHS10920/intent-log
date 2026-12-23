"""012 AC-02,05,06 Git admission and isolated sample runs."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from examples.orca_orders import git
from examples.orca_delivery import prepare, assign, commit, DeliveryError
from examples.orca_run import coordinate
from experiments.local_repair_sandbox import Sandbox, SandboxUnavailable
from intentlog.log import EventLog


class GitAdmission(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()/'demo'
        prepare(self.root)
        self.b = assign(self.root,'one')['B']

    def test_draft_ignored_delivery_frozen_once(self):
        b = self.b
        self.assertIsNone(b.collect())
        commit(b.path, {'client.py':'# draft'}, 'work in progress')
        self.assertIsNone(b.collect())
        commit(b.path, {'client.py':'# final','examples.json':'[]'}, b.marker)
        first = b.collect()
        self.assertEqual(first, b.collect())
        self.assertEqual(first[1]['client.py'], b'# final')
        commit(b.path, {'client.py':'# changed'}, b.marker)
        with self.assertRaises(DeliveryError):
            b.collect()

    def test_wrong_attempt_and_mixed_markers(self):
        for name,marker in [('wrong','Intent-Delivery: something-else'),('duplicate',None)]:
            b = assign(self.root,name)['B']
            commit(b.path, {'client.py':'# final','examples.json':'[]'}, marker or b.marker+'\n'+b.marker)
            with self.assertRaises(DeliveryError):
                b.collect()

    def test_outside_scope_even_if_reverted(self):
        b = self.b
        commit(b.path, {'other':'draft'},'WIP')
        git(b.path,'rm','other')
        commit(b.path, {'client.py':'# final','examples.json':'[]'}, b.marker)
        with self.assertRaises(DeliveryError):
            b.collect()

    def test_wrong_repository_base_and_missing_files(self):
        b = self.b
        prepare(self.root/'other')
        b.common = self.root/'other'/'Orders'/'.git'
        with self.assertRaises(DeliveryError):
            b.collect()
        b = assign(self.root,'base')['B']
        commit(b.path, {'client.py':'# draft'}, 'WIP')
        b.base = git(b.path,'rev-parse','HEAD').decode().strip()
        git(b.path,'commit','--amend','-qm','wrong base')
        with self.assertRaises(DeliveryError):
            b.collect()
        b = assign(self.root,'missing')['B']
        commit(b.path, {'client.py':'# final'}, b.marker)
        with self.assertRaises(ValueError):
            b.collect()
        self.assertFalse(b.delivered)

    def test_rewrite_or_wrong_branch(self):
        b = self.b
        commit(b.path, {'client.py':'# draft'},'WIP')
        self.assertIsNone(b.collect())
        git(b.path,'commit','--amend','-qm','rewritten')
        with self.assertRaises(DeliveryError):
            b.collect()
        git(b.path,'switch','-qc','other')
        with self.assertRaises(DeliveryError):
            b.collect()


class DemoTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_commits(self):
        try:
            Sandbox().selfcheck()
        except SandboxUnavailable as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()/'demo'
            prepare(root)
            for mode in ('late','early','compatible','invalid'):
                with self.subTest(mode=mode):
                    log = EventLog(':memory:')
                    self.addCleanup(log.close)
                    end = await asyncio.wait_for(coordinate(root, log, mode, mode, 1, interval=.01), 30)
                    events = log.read(mode)
                    self.assertEqual(events[-1],end)
                    self.assertEqual(end['payload']['status']=='complete', mode!='invalid')
                    def select(kind):
                        return [e for e in events if e['type']==kind]
                    repairs = select('repair_started')
                    self.assertEqual(len(repairs), int(mode in ('early','late')))
                    if mode=='invalid':
                        self.assertFalse(select('upstream_published'))
                        continue
                    self.assertEqual(len(select('delivery_received')), 3+len(repairs))
                    self.assertEqual(len(select('materials_received')), 3+len(repairs))
                    self.assertNotIn('checkpoint_delivered', json.dumps(events))
                    self.assertNotIn('def build_query', json.dumps(events))
                    self.assertEqual(len(select('candidate_basis_checked')), int(mode=='early'))
                    if repairs:
                        job = select('attempt_assigned')[-1]['payload']
                        self.assertEqual(job['owner'],'B')
                        self.assertEqual(len(job['failed_checks']),4)
                        self.assertEqual(job['dependency'],select('upstream_published')[0]['payload']['snapshot'])
                        seqs = end['payload']['bundle_seqs']
                        self.assertLess(repairs[0]['seq'], seqs['C'])
                        self.assertLess(seqs['C'], seqs['B'])
                        self.assertEqual(events[seqs['B']-1]['payload']['files'],
                                         select('delivery_received')[-1]['payload']['files'])
