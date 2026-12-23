"""011 AC-01–07. Git objects are real, execution requires the D2 sandbox."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from experiments.local_repair_sandbox import Sandbox, SandboxUnavailable
from examples.orca_orders import create, git
from examples.orca_compare import inspect_sample, compare, evaluate, Invalid

FOUR = ['client.paid', 'client.pending', 'examples.paid', 'examples.pending']


class Compatibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name).resolve()
        create(cls.root)
        cls.info = inspect_sample(cls.root)
        cls.commits = cls.info['versions']

    def selection(self, b=1, c=0):
        return dict(old=self.commits['A'][1], new=self.commits['A'][0],
                    B=self.commits['B'][b], C=self.commits['C'][c])

    def test_clean_merge_and_frozen_dirty_worktree(self):
        git(self.root/'Orders', 'merge-tree', '--write-tree', 'api', 'client~1')
        git(self.root/'Orders', 'merge-tree', '--write-tree', 'api', 'format')
        dirty = self.root/'Client'/'client.py'
        before = dirty.read_bytes()
        dirty.write_text('ignored')
        try:
            self.assertEqual(inspect_sample(self.root), self.info)
            with patch('examples.orca_compare.Sandbox.selfcheck', side_effect=SandboxUnavailable()):
                with self.assertRaises(SandboxUnavailable):
                    compare(self.root, self.info, self.selection())
            self.assertEqual(dirty.read_text(), 'ignored')
        finally:
            dirty.write_bytes(before)

    def test_real_combinations(self):
        try:
            Sandbox().selfcheck()
        except SandboxUnavailable as exc:
            self.skipTest(str(exc))
        first = compare(self.root, self.info, self.selection())
        self.assertEqual(first, compare(self.root, self.info, self.selection()))
        self.assertEqual(first['added'], FOUR)
        self.assertEqual(first['old'], [])
        self.assertEqual(first['new'], FOUR)
        self.assertEqual(first['commits'], self.selection())
        self.assertEqual(len(first['hashes']), 5)
        self.assertEqual(first['hashes']['B/client.py'], hashlib.sha256(
            git(self.root/'Client', 'show', 'HEAD~1:client.py')).hexdigest())
        self.assertTrue(all(first['owners'][name] == 'B' for name in FOUR))
        self.assertEqual(len(first['suite']), 64)
        second = compare(self.root, self.info, self.selection(b=0))
        self.assertEqual(second['removed'], FOUR)
        self.assertFalse(second['new'])
        broken = compare(self.root, self.info, self.selection(c=1))
        self.assertEqual(broken['added'], FOUR)
        self.assertEqual(broken['persistent'], ['formatting.holdout'])

    def test_reject_before_execution(self):
        with patch('examples.orca_compare.Sandbox.selfcheck') as check:
            for change in [dict(old='--help'), dict(new=self.selection()['old']),
                           dict(B=self.selection()['new']), dict(C='deadbeef')]:
                with self.subTest(change=change), self.assertRaises(Invalid):
                    compare(self.root, self.info, {**self.selection(), **change})
            check.assert_not_called()

    def test_stale_head_and_bad_objects(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            create(root)
            preview = inspect_sample(root)
            path = root/'Client'/'client.py'
            for kind in ('large', 'link', 'missing'):
                if kind == 'large':
                    path.write_bytes(b'x'*16385)
                elif kind == 'link':
                    path.unlink()
                    path.symlink_to('examples.json')
                else:
                    path.unlink()
                git(root/'Client', 'add', '-A')
                git(root/'Client', 'commit', '-qm', kind)
                info = inspect_sample(root)
                chosen = {k:info['versions'][owner][i] for k,owner,i in
                          [('old','A',1),('new','A',0),('B','B',0),('C','C',0)]}
                with self.assertRaisesRegex(Invalid, '预览'):
                    compare(root, preview, chosen)
                with self.assertRaises(Invalid):
                    compare(root, info, chosen)

    def test_worktree_replaced_by_another_repository(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            create(root)
            (root/'Format').rename(root/'Elsewhere')
            with self.assertRaises(Invalid):
                inspect_sample(root)
            git(root, 'init', '-q', 'Format')
            with self.assertRaises(Invalid):
                inspect_sample(root)

    def test_unreliable_execution_is_not_a_comparison(self):
        sandbox = Sandbox()
        sandbox.verified = True
        for reason, code, output in [('timeout',0,'{}'),('output_limit',0,'{}'),
                                     (None,1,'{}'),(None,0,'!'),(None,0,'{}')]:
            with patch.object(sandbox, 'run', return_value=dict(reason=reason, returncode=code,
                                                                stdout=output)):
                with self.assertRaises(Invalid):
                    evaluate(sandbox, {}, {})
