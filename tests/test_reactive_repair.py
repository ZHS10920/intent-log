"""007 AC-01–10/14: actual snapshots, finite reactivation and termination boundaries."""

import asyncio
import itertools
from pathlib import Path
import tempfile
import unittest

from tests.test_local_repair import RepairD4 as BaseD4
from intentlog.local_repair import ArtifactStore, project_artifacts
from intentlog.log import EventLog
from intentlog.reactive_repair import run_reactive
from experiments.reactive_repair_sweep import TimingPlan, offline_configurations


class RepairD4(BaseD4):
    """007-only D4 oracle for known deterministic source; never executes Python."""
    async def validate_artifact(self,artifact,value,ctx,files):
        c=ctx['contract']
        if artifact=='api_contract.json':return {'contract.migration':value==self.domain.expected(ctx['scenario'])}
        if artifact=='client.py':
            correct=isinstance(value,str) and repr(c['query_parameter']) in value and repr(c['status_map']) in value
            return {'client.paid':correct,'client.pending':correct,
                    'client.invalid':isinstance(value,str) and 'raise ValueError' in value}
        if artifact=='examples.json':
            shape=(isinstance(value,list) and len(value)==2 and all(isinstance(v,dict) and set(v)=={'input_status','request'} for v in value)
                   and {v['input_status'] for v in value}=={'paid','pending'})
            values={v['input_status']:v['request'] for v in value} if shape else {}
            tests={'examples.shape':shape}
            for status in ('paid','pending'):
                tests['examples.'+status]=values.get(status)=={'method':c['method'],'path':c['path'],
                    'query':{c['query_parameter']:c['status_map'][status]}}
            source=files.get('client.py','')
            tests['examples.client']=all(tests.values()) and repr(c['query_parameter']) in source and repr(c['status_map']) in source
            return tests
        expected=('def format_orders(records):\n'
                  '    return "\\n".join("{}: {:.2f}".format(r["id"], r["amount_cents"] / 100) for r in records)\n')
        return {key:value==expected for key in ('formatting.records','formatting.empty','formatting.holdout')}

    async def evaluate(self,contents,scenario):
        from domains.d2_api import CHECK_IDS
        context={'scenario':scenario,'contract':self.domain.expected(scenario)}
        return {a:await self.validate_artifact(a,contents[a],context,contents) if a in contents else
                {key:False for key in keys} for a,keys in CHECK_IDS.items()}


class ReactiveRepairTests(unittest.TestCase):
    def run_one(self, arm='L', scenario='H', timing='H4', domain=None):
        domain = domain or RepairD4()
        with tempfile.TemporaryDirectory() as folder:
            ticks, durations = itertools.count(), itertools.count()
            log = EventLog(':memory:',clock=lambda:float(next(ticks)))
            try:
                row = asyncio.run(run_reactive(log,domain,'case',arm,scenario,
                    ArtifactStore(Path(folder),domain.plan['owners']),
                    schedule=TimingPlan(timing) if timing else None,
                    timer=lambda:float(next(durations)),timeout_s=1))
                return log.read('case'),row
            finally:
                log.close()

    def test_matrix_replays_34_runs_with_fixed_truth(self):
        """AC-02/03/04/06: E reads actual first snapshot, not a forced v1."""
        configs=offline_configurations()
        self.assertEqual(len(configs),17)
        for arm,scenario,timing in configs:
            with self.subTest(arm=arm,scenario=scenario,timing=timing):
                first,row=self.run_one(arm,scenario,timing)
                second,row2=self.run_one(arm,scenario,timing)
                self.assertEqual(first,second)
                self.assertEqual(row,row2)
                expected=0 if arm=='S' or scenario=='N' or timing=='H1' else (2 if arm=='E' or timing=='H4' else 1)
                self.assertEqual(row['repairs'],expected)
                self.assertEqual((row['completed_roles'],row['completed_artifacts'],row['test_failed']),(3,4,0))
                self.assertEqual(row['outcome'],'complete')
                self.assertEqual(first[-1]['type'],'run_finished')
                self.assertTrue(all(e['payload'].get('worker_id')!='C' for e in first if e['type']=='feedback_delivered'))
                in_flight=set()
                for event in first:
                    payload=event['payload']
                    if event['type']=='step_started':
                        self.assertNotIn(payload['worker_id'],in_flight)
                        in_flight.add(payload['worker_id'])
                    elif event['type'] in ('artifact_submitted','step_failed'):
                        in_flight.remove(payload.get('worker_id',payload.get('owner')))
                self.assertEqual(in_flight,set())

    def test_d4_evaluation_exposes_all_frozen_check_ids(self):
        """AC-01/03: D4 report uses the same eleven IDs, without executing code."""
        from domains.d2_api import CHECK_IDS
        events,row=self.run_one()
        evaluation=next(e['payload']['tests'] for e in reversed(events) if e['type']=='evaluation_recorded')
        self.assertEqual({a:set(c) for a,c in evaluation.items()},{a:set(c) for a,c in CHECK_IDS.items()})
        self.assertEqual(row['test_passed'],11)

    def test_duplicate_rechecks_do_not_repeat_test_or_repair_calls(self):
        """AC-05/06: repeated notices share a check key rather than consume quota."""
        class Counted(RepairD4):
            def __init__(self):super().__init__();self.check_keys=[]
            async def validate_artifact(self,artifact,value,ctx,files):
                if 'depends_on' in ctx:
                    from intentlog.local_repair import digest
                    self.check_keys.append((artifact,digest(value),ctx['depends_on']['fingerprint']))
                return await super().validate_artifact(artifact,value,ctx,files)
        domain=Counted();events,row=self.run_one(domain=domain)
        self.assertEqual(len(domain.check_keys),len(set(domain.check_keys)))
        self.assertEqual(row['repairs'],2)

    def test_unbarriered_consumer_finishes_while_producer_is_still_working(self):
        """AC-02/04/08: no fixture hooks; slow A cannot block B's initial delivery."""
        async def exercise():
            log=EventLog(':memory:');domain=RepairD4();release=asyncio.Event()
            original=domain.generate_artifact
            async def delayed(artifact,ctx,repair):
                if artifact==domain.plan['producer']:
                    await release.wait()
                return await original(artifact,ctx,repair)
            domain.generate_artifact=delayed
            with tempfile.TemporaryDirectory() as folder:
                task=asyncio.create_task(run_reactive(log,domain,'natural','L','H',ArtifactStore(Path(folder),domain.plan['owners']),timeout_s=1))
                try:
                    for _ in range(100):
                        if any(e['type']=='owner_initial_done' and e['payload']['worker_id']=='B' for e in log.read('natural')):
                            break
                        await asyncio.sleep(0)
                    self.assertIn('examples.json',project_artifacts(log.read('natural')))
                    self.assertFalse(task.done())
                    release.set()
                    row=await asyncio.wait_for(task,1)
                    self.assertEqual(row['repairs'],2)
                    self.assertGreater(row['reactivation_jobs'],0)
                    self.assertEqual(row['outcome'],'complete')
                finally:
                    if not task.done():
                        task.cancel();await asyncio.gather(task,return_exceptions=True)
            log.close()
        asyncio.run(exercise())

    def test_global_repair_quota_and_failed_outcome_terminate(self):
        """AC-05/09: waking a completed owner never resets artifact quota."""
        events,row=self.run_one(domain=RepairD4(broken=True))
        requests=[e for e in events if e['type']=='repair_requested' and e['payload']['artifact']=='client.py']
        self.assertEqual(len(requests),2)
        self.assertEqual(row['outcome'],'incomplete')
        self.assertLess(row['completed_artifacts'],4)
        self.assertLessEqual(row['logical_calls'],12)

    def test_direct_message_never_reads_audit_log_for_runtime_state(self):
        """AC-12: M retains the same checks and termination, without log reads."""
        async def exercise():
            log=EventLog(':memory:');read=log.read
            def forbidden(*args):
                raise AssertionError('M used audit log')
            log.read=forbidden
            domain=RepairD4()
            with tempfile.TemporaryDirectory() as folder:
                try:
                    row=await run_reactive(log,domain,'M','M','H',ArtifactStore(Path(folder),domain.plan['owners']),schedule=TimingPlan('H4'),timeout_s=1)
                    self.assertEqual(row['completed_artifacts'],4)
                    self.assertEqual(read('M')[-1]['type'],'run_finished')
                finally:
                    log.close()
        asyncio.run(exercise())

    def test_fault_timeout_and_cancel_cleanup_all_tasks(self):
        """AC-08/10: no false success or orphan owner loops."""
        async def exercise(arm,kind):
            log=EventLog(':memory:');domain=RepairD4();entered=asyncio.Event()
            async def broken(*args):
                entered.set()
                if kind=='fault':raise RuntimeError('injected')
                await asyncio.Event().wait()
            domain.generate_artifact=broken
            with tempfile.TemporaryDirectory() as folder:
                task=asyncio.create_task(run_reactive(log,domain,'broken',arm,'H',ArtifactStore(Path(folder),domain.plan['owners']),timeout_s=.03))
                if kind=='cancel':
                    await asyncio.wait_for(entered.wait(),1);task.cancel()
                with self.assertRaises({'fault':RuntimeError,'timeout':asyncio.TimeoutError,'cancel':asyncio.CancelledError}[kind]):
                    await task
                self.assertEqual(log.read('broken')[-1]['type'],'run_interrupted')
                self.assertFalse([t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()])
            log.close()
        for arm in ('S','E','M','L'):
            for kind in ('fault','timeout','cancel'):
                with self.subTest(arm=arm,kind=kind):asyncio.run(exercise(arm,kind))

    def test_c_can_publish_while_b_repair_is_waiting(self):
        """AC-05/07: owner serialization does not become a global inference lock."""
        async def exercise():
            log=EventLog(':memory:');domain=RepairD4()
            entered,release=asyncio.Event(),asyncio.Event();original=domain.generate_artifact
            async def held(artifact,ctx,repair):
                if artifact=='formatting.py':await entered.wait()
                if artifact=='client.py' and repair:
                    entered.set();await release.wait()
                return await original(artifact,ctx,repair)
            domain.generate_artifact=held
            with tempfile.TemporaryDirectory() as folder:
                task=asyncio.create_task(run_reactive(log,domain,'held','L','H',ArtifactStore(Path(folder),domain.plan['owners']),schedule=TimingPlan('H2'),timeout_s=1))
                try:
                    await asyncio.wait_for(entered.wait(),1)
                    for _ in range(100):
                        if 'formatting.py' in project_artifacts(log.read('held')):break
                        await asyncio.sleep(0)
                    self.assertIn('formatting.py',project_artifacts(log.read('held')))
                    self.assertFalse(task.done());release.set()
                    self.assertEqual((await asyncio.wait_for(task,1))['outcome'],'complete')
                finally:
                    if not task.done():task.cancel();await asyncio.gather(task,return_exceptions=True)
            log.close()
        asyncio.run(exercise())

    def test_latest_update_during_final_evaluation_is_processed_before_finish(self):
        """AC-08: a final evaluation result cannot close an obsolete frontier."""
        class Capture:
            name='final-boundary'
            async def __call__(self,point,artifact,run):self.run=run
        async def exercise():
            log=EventLog(':memory:');domain=RepairD4();hook=Capture();original=domain.evaluate;inserted=[]
            async def evaluate(contents,scenario):
                checks=await original(contents,scenario)
                if not inserted:
                    run=hook.run;entry=run.state()['client.py']
                    value='# same behavior, new own version\n'+contents['client.py']
                    stored=run.store.put('late-final','B','client.py',value)
                    source=run.emit('artifact_submitted',dict(stored,command_id='late-final',depends_on=run.context('client.py')['depends_on']))
                    run.emit('artifact_published',dict(stored,source_seq=source['seq'],supersedes_seq=entry['seq'],phase='latest'))
                    inserted.append(source['seq'])
                return checks
            domain.evaluate=evaluate
            with tempfile.TemporaryDirectory() as folder:
                try:
                    row=await run_reactive(log,domain,'final','L','H',ArtifactStore(Path(folder),domain.plan['owners']),schedule=hook,timeout_s=1)
                    self.assertEqual(row['outcome'],'complete')
                    events=log.read('final')
                    self.assertTrue(any(e['type']=='evaluation_superseded' for e in events))
                    self.assertGreater(row['consumed_through_seq'],inserted[0])
                    self.assertTrue(any(e['type']=='artifact_revalidated' and e['payload']['artifact']=='examples.json' for e in events))
                finally:log.close()
        asyncio.run(exercise())

    def test_stale_candidate_reloads_new_base_before_regeneration(self):
        """AC-07: suspended validation cannot overwrite a newer own version."""
        class Interleave(TimingPlan):
            def __init__(self):super().__init__('H2');self.inserted=False
            async def __call__(self,point,artifact,run):
                await super().__call__(point,artifact,run)
                if point=='publish' and artifact=='client.py' and run.attempts.get(artifact)==1 and not self.inserted:
                    self.inserted=True
                    ctx=run.context(artifact)
                    value='# preserve this new base\n'+(await run.domain.generate_artifact(artifact,ctx,False))
                    stored=run.store.put('new-base','B',artifact,value)
                    source=run.emit('artifact_submitted',dict(stored,command_id='new-base',depends_on=ctx['depends_on']))
                    run.emit('artifact_published',dict(stored,source_seq=source['seq'],supersedes_seq=None,phase='latest'))
        async def exercise():
            log=EventLog(':memory:');domain=RepairD4();hook=Interleave()
            with tempfile.TemporaryDirectory() as folder:
                try:
                    row=await run_reactive(log,domain,'stale','L','H',ArtifactStore(Path(folder),domain.plan['owners']),schedule=hook,timeout_s=1)
                    self.assertEqual(row['outcome'],'complete')
                    requests=[c for a,c,r in domain.requests if a=='client.py' and r]
                    self.assertTrue(requests[-1]['current'].startswith('# preserve this new base'))
                    self.assertGreater(requests[-1]['base_seq'],0)
                finally:log.close()
        asyncio.run(exercise())

    def test_failed_producer_is_not_classified_as_before_read_success(self):
        """AC-09/12: absence of a valid v2 has its own exposure denominator."""
        class InvalidProducer(RepairD4):
            async def generate_artifact(self,artifact,context,repair):
                if artifact==self.plan['producer']:return {}
                return await super().generate_artifact(artifact,context,repair)
        events,row=self.run_one(domain=InvalidProducer(),timing=None)
        self.assertEqual(row['outcome'],'incomplete')
        self.assertEqual(row['exposure'],'no_valid_producer')
        self.assertEqual(row['producer_corrections'],1)
        self.assertEqual(events[-1]['type'],'run_finished')

    def test_invalid_configuration_refuses_before_log_mutation(self):
        """AC-01/10: NaN or infinite timeouts cannot disable bounded waiting."""
        async def exercise(value):
            log=EventLog(':memory:');domain=RepairD4()
            with tempfile.TemporaryDirectory() as folder:
                try:
                    with self.assertRaises(ValueError):
                        await run_reactive(log,domain,'invalid','L','H',ArtifactStore(Path(folder),domain.plan['owners']),timeout_s=value)
                    self.assertEqual(log.read('invalid'),[])
                finally:log.close()
        for value in (0,-1,float('nan'),float('inf')):
            with self.subTest(value=value):asyncio.run(exercise(value))

    def test_inflight_examples_wait_for_dirty_client_before_spending_repairs(self):
        """AC-05/07: don't repair a dependent against a known-invalid upstream."""
        class Consistent(RepairD4):
            async def validate_artifact(self,artifact,value,ctx,files):
                checks=await super().validate_artifact(artifact,value,ctx,files)
                if artifact=='examples.json':
                    checks['examples.client']=repr(ctx['contract']['query_parameter']) in files.get('client.py','')
                return checks
        class DuringExamples:
            name='during-examples'
            async def __call__(self,point,artifact,run):
                if point=='publish' and artifact==run.producer:
                    await run.generating[run.plan['consumer'][1]].wait()
                if point=='generate' and artifact==run.plan['consumer'][1] and not run.attempts.get(artifact):
                    await run.published[run.producer].wait()
        async def exercise():
            log=EventLog(':memory:');domain=Consistent()
            with tempfile.TemporaryDirectory() as folder:
                try:
                    row=await run_reactive(log,domain,'inflight','L','H',ArtifactStore(Path(folder),domain.plan['owners']),schedule=DuringExamples(),timeout_s=1)
                    self.assertEqual(row['outcome'],'complete')
                    repairs=[a for a,c,r in domain.requests if r]
                    self.assertEqual(repairs,['client.py','examples.json'])
                finally:log.close()
        asyncio.run(exercise())


if __name__=='__main__':unittest.main()
