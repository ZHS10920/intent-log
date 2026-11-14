"""007 AC-01/11/12/14: separate phase ledger, fixed scopes, no network in tests."""

import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.test_local_repair import RepairD4
from intentlog.domain import RawOutput
from experiments.reactive_repair_sweep import configurations, preflight, run_grid


class SweepD4(RepairD4):
    def __init__(self,client,sandbox):super().__init__();self.client=client
    async def generate_artifact(self,artifact,context,repair):
        value=await super().generate_artifact(artifact,context,repair)
        await asyncio.get_running_loop().run_in_executor(None,self.client.complete_for,context['command_id'],'s','u',1024)
        return value


class FakeTransport:
    def complete(self,*args):return RawOutput('{}',{'prompt_tokens':20,'completion_tokens':10},0)


class FakeSandbox:
    def selfcheck(self):return {'verified':True,'test_double':True}


class ReactiveSweepTests(unittest.TestCase):
    def test_matrix_and_largest_prompt_fit_approved_plan(self):
        self.assertEqual(configurations(True),[('L','H',1,'H4'),('L','N',1,'N4')])
        jobs=configurations(False)
        self.assertEqual(len(jobs),16)
        self.assertTrue(all(schedule is None for _,_,_,schedule in jobs))
        self.assertLessEqual(preflight()['largest_estimated_input'],8192)
        self.assertEqual(preflight()['max_stage_cny'],'25.4803968')

    def test_fake_pilot_and_grid_keep_separate_budget_and_frozen_sources(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ',{'DEEPSEEK_API_KEY':'dummy-not-a-real-key'}):
            root=Path(folder);ledger=root/'007-budget.jsonl'
            kwargs=dict(domain_factory=SweepD4,sandbox_factory=FakeSandbox,client_factory=FakeTransport,progress=False)
            pilot=run_grid(root/'pilot',True,ledger,**kwargs)
            self.assertEqual(len(pilot),2)
            self.assertEqual(pilot[0]['exposure'],'after_consumer_done')
            rows=run_grid(root/'grid',False,ledger,**kwargs)
            self.assertEqual(len(rows),16)
            self.assertTrue(all(r['completed_artifacts']==4 for r in rows))
            self.assertTrue(all(r['schedule']=='natural' for r in rows))
            self.assertTrue(all(r['unknown_usage_calls']==0 for r in rows))
            with self.assertRaises(FileExistsError):run_grid(root/'grid',False,ledger,**kwargs)
            with self.assertRaises(RuntimeError):run_grid(root/'retry',True,ledger,**kwargs)
            self.assertFalse((root/'retry').exists())

    def test_isolation_failure_never_starts_scan_or_model(self):
        class BadSandbox:
            def selfcheck(self):raise RuntimeError('isolation unavailable')
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with self.assertRaises(RuntimeError):run_grid(root/'out',True,root/'budget.jsonl',sandbox_factory=BadSandbox)
            self.assertFalse((root/'out').exists())
            self.assertFalse((root/'budget.jsonl').exists())


if __name__=='__main__':unittest.main()
