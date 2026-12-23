"""008 T-09a acceptance. The end-to-end test needs the D2 macOS sandbox."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from experiments.local_repair_sandbox import Sandbox, SandboxUnavailable

ROOT = Path(__file__).resolve().parents[1]


class APIMigrationExampleTests(unittest.TestCase):
    def test_entry_checks_sandbox_before_running(self):
        from examples.api_migration import main
        from unittest.mock import patch
        with patch('examples.api_migration.Sandbox.selfcheck',
                   side_effect=SandboxUnavailable('sandbox isolation unavailable')):
            with self.assertRaisesRegex(SystemExit, 'sandbox isolation unavailable'):
                main()

    def test_one_command_migrates_real_client(self):
        try:
            Sandbox().selfcheck()
        except SandboxUnavailable as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([sys.executable, '-B', '-m', 'examples.api_migration'],
                                    cwd=tmp, capture_output=True, text=True, check=True,
                                    env={'PATH':os.defpath, 'PYTHONPATH':str(ROOT)})
            report = json.loads(result.stdout)
            folder = Path(report['evidence'])
            with sqlite3.connect(f"file:{folder}/events.sqlite?mode=ro", uri=True) as db:
                rows = [(seq, kind, json.loads(payload)) for seq,kind,payload in db.execute(
                    'select seq,type,payload from events order by seq')]
            def events(kind):
                return [(s,p) for s,k,p in rows if k == kind]
            initial_b, initial_c, updated_b = events('bundle_published')
            self.assertEqual([p['owner'] for _,p in (initial_b,initial_c,updated_b)], ['B','C','B'])
            (source_seq,source), = events('upstream_published')
            self.assertGreater(source_seq,initial_c[0])
            (check_seq, check), = events('published_bundle_rechecked')
            self.assertEqual(check['bundle_seq'], initial_b[0])
            self.assertTrue({'client.paid','client.pending','examples.paid','examples.pending'} <= set(check['failed_checks']))
            (_,job), = events('repair_started')
            self.assertEqual((job['owner'],job['recheck_seq']),('B',check_seq))
            (_,end), = events('run_finished')
            self.assertEqual(end['status'],'complete')
            self.assertEqual(end['bundle_seqs'],{'B':updated_b[0],'C':initial_c[0]})
            (seq, final), = events('integration_checked')
            self.assertEqual((seq,final['failed_checks'],final['source_seq']), (end['evaluation_seq'],[],source_seq))
            checks=json.loads((folder/'final-checks.json').read_text())
            self.assertEqual(len(checks['client.py']),3)
            self.assertTrue(checks['client.py']['client.invalid'])
            self.assertTrue(all(v for group in checks.values() for v in group.values()))
