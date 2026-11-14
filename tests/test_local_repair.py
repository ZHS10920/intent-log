"""006 AC-01–09/11/14: controlled D4 workers, actual snapshots, no model/network."""

import asyncio
import itertools
from pathlib import Path
import tempfile
import unittest

from domains.d2_api import APIRepairDomain, INITIAL_CONTRACT
from domains.d4_sim import D4Sim
from intentlog.local_repair import ArtifactStore, run_repair, project_artifacts
from intentlog.log import EventLog


class RepairD4(D4Sim):
    """A deterministic worker; re-evaluates every response from its actual input."""
    def __init__(self, broken=False):
        super().__init__(m=2, p=1, q=0, seed=20261109)
        self.plan = APIRepairDomain.plan
        self.domain = APIRepairDomain(None, None)
        self.broken = broken
        self.requests = []

    def initial(self):
        return self.domain.initial()

    def fingerprint(self, artifact, snapshot):
        return self.domain.fingerprint(artifact, snapshot)

    async def generate_artifact(self, artifact, context, repair):
        self.requests.append((artifact, context, repair))
        await asyncio.sleep(0)
        if artifact == 'api_contract.json':
            return self.domain.expected(context['scenario'])
        if artifact == 'client.py':
            if self.broken:
                return 'def build_query(status):\n    return {}\n'
            contract = context['contract']
            return ('def build_query(status):\n'
                    '    mapping = %r\n'
                    '    if status not in mapping:\n        raise ValueError("invalid status")\n'
                    '    return {"method": "GET", "path": "/orders", "query": {%r: mapping[status]}}\n'
                    % (contract['status_map'], contract['query_parameter']))
        if artifact == 'examples.json':
            c = context['contract']
            return [{'input_status': s, 'request': {'method': 'GET', 'path': '/orders',
                    'query': {c['query_parameter']: c['status_map'][s]}}} for s in ('paid', 'pending')]
        return ('def format_orders(records):\n'
                '    return "\\n".join("{}: {:.2f}".format(r["id"], r["amount_cents"] / 100) for r in records)\n')

    async def validate_artifact(self, artifact, content, context, files):
        if artifact == 'api_contract.json':
            return {'contract.migration': content == self.domain.expected(context['scenario'])}
        if artifact == 'client.py':
            c = context['contract']
            return {'client.request': (repr(c['query_parameter']) in content and
                                      repr(c['status_map']) in content and not self.broken)}
        if artifact == 'examples.json':
            c = context['contract']
            return {'examples.requests': all(x['request']['query'] ==
                    {c['query_parameter']: c['status_map'][x['input_status']]} for x in content)}
        return {'formatting.records': True}

    async def evaluate(self, contents, scenario):
        context = {'scenario': scenario, 'contract': self.domain.expected(scenario)}
        result = {}
        for artifact in self.plan['owners']:
            if artifact not in contents:
                result[artifact] = {'missing': False}
            else:
                result[artifact] = await self.validate_artifact(artifact, contents[artifact], context, contents)
        return result


class LocalRepairTests(unittest.TestCase):
    def run_one(self, arm='L', scenario='H', domain=None):
        with tempfile.TemporaryDirectory() as folder:
            log = EventLog(':memory:', clock=lambda: float(next(ticks)))
            ticks = itertools.count()
            durations = itertools.count()
            try:
                row = asyncio.run(run_repair(log, domain or RepairD4(), 'test', arm, scenario,
                                            ArtifactStore(Path(folder), APIRepairDomain.plan["owners"]),
                                            timer=lambda: float(next(durations))))
                return log.read('test'), row
            finally:
                log.close()

    def test_harmful_change_repairs_latest_dependency_and_preserves_coverage(self):
        """AC-02/04/05/06/11: S uses v2; parallel workers genuinely start at v1."""
        for arm in ('S', 'E', 'M', 'L'):
            with self.subTest(arm=arm):
                domain = RepairD4()
                events, row = self.run_one(arm, domain=domain)
                self.assertEqual((row['completed_roles'], row['completed_artifacts']), (3, 4))
                self.assertEqual(row['test_failed'], 0)
                first = next(c for a, c, r in domain.requests if a == 'client.py')
                self.assertEqual(first['contract']['query_parameter'], 'state' if arm == 'S' else 'status')
                examples = next(c for a, c, r in domain.requests if a == 'examples.json')
                self.assertIn('client.py', examples['files'])
                self.assertEqual(row['repairs'], 0 if arm == 'S' else (2 if arm == 'E' else 1))
                self.assertEqual(events[-1]['type'], 'run_finished')
                self.assertEqual(len(project_artifacts(events)), 4)

    def test_benign_change_does_not_rewrite_or_notify_unrelated_worker(self):
        """AC-03/04: whole-document hashes are not conflict truth."""
        for arm in ('S', 'E', 'M', 'L'):
            events, row = self.run_one(arm, 'N')
            self.assertEqual((row['repairs'], row['test_failed']), (0, 0))
            self.assertFalse(any(e['type'] == 'repair_requested' for e in events))
            self.assertFalse(any(e['type'] == 'feedback_delivered' and
                                 e['payload']['worker_id'] == 'C' for e in events))

    def test_repair_exhaustion_is_reported_without_replacing_good_artifacts(self):
        """AC-05/08: finite attempts and failed delivery, never false success."""
        events, row = self.run_one(domain=RepairD4(broken=True))
        self.assertLess(row['completed_artifacts'], 4)
        self.assertGreater(row['test_failed'], 0)
        repairs = [e for e in events if e['type'] == 'repair_requested' and
                   e['payload']['artifact'] == 'client.py']
        self.assertEqual(len(repairs), 2)
        self.assertIn('artifact_failed', [e['type'] for e in events])

    def test_duplicate_command_and_path_scope_are_checked_before_write(self):
        """AC-05/06/14: idempotency is about command identity, not retry timing."""
        with tempfile.TemporaryDirectory() as folder:
            store = ArtifactStore(Path(folder), APIRepairDomain.plan["owners"])
            first = store.put('B/client.py/0', 'B', 'client.py', 'pass')
            self.assertEqual(store.put('B/client.py/0', 'B', 'client.py', 'pass'), first)
            for owner, name, content in [('C', 'client.py', 'pass'), ('B', '../escape', 'pass'),
                                         ('B', 'client.py', 'different')]:
                with self.assertRaises(ValueError):
                    store.put('B/client.py/0', owner, name, content)

    def test_invalid_configuration_and_cancel_preserve_no_success(self):
        """AC-01/09: abort cleans all tasks and retains interrupted history."""
        async def exercise():
            log = EventLog(':memory:')
            with tempfile.TemporaryDirectory() as folder:
                store = ArtifactStore(Path(folder), APIRepairDomain.plan["owners"])
                with self.assertRaises(ValueError):
                    await run_repair(log, RepairD4(), 'bad', 'bad', 'H', store)
                self.assertEqual(log.read('bad'), [])
                domain = RepairD4()
                entered = asyncio.Event()
                async def stuck(*args):
                    entered.set()
                    await asyncio.Event().wait()
                domain.generate_artifact = stuck
                task = asyncio.create_task(run_repair(log, domain, 'cancel', 'L', 'H', store))
                await asyncio.wait_for(entered.wait(), 1)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(log.read('cancel')[-1]['type'], 'run_interrupted')
                self.assertEqual([t for t in asyncio.all_tasks() if t is not asyncio.current_task()
                                  and not t.done()], [])
            log.close()
        asyncio.run(exercise())

    def test_unrelated_worker_publishes_while_repair_is_suspended(self):
        """AC-07: hold B's model request and make C ready at exactly that point."""
        async def exercise():
            log = EventLog(':memory:')
            domain = RepairD4()
            entered, release = asyncio.Event(), asyncio.Event()
            original = domain.generate_artifact
            async def held(artifact, ctx, repair):
                if artifact == 'formatting.py':
                    await entered.wait()
                if artifact == 'client.py' and repair:
                    entered.set()
                    await release.wait()
                return await original(artifact, ctx, repair)
            domain.generate_artifact = held
            with tempfile.TemporaryDirectory() as folder:
                task = asyncio.create_task(run_repair(log, domain, 'held', 'L', 'H',
                    ArtifactStore(Path(folder), domain.plan['owners'])))
                try:
                    await asyncio.wait_for(entered.wait(), 1)
                    for _ in range(20):
                        if 'formatting.py' in project_artifacts(log.read('held')):
                            break
                        await asyncio.sleep(0)
                    self.assertIn('formatting.py', project_artifacts(log.read('held')))
                    self.assertFalse(task.done())
                    release.set()
                    await asyncio.wait_for(task, 1)
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
            log.close()
        asyncio.run(exercise())

    def test_replay_with_logical_clock_and_dependency_scope(self):
        """AC-04/14: only actual declared dependencies, deterministic D4 decisions."""
        events, _ = self.run_one()
        replay, _ = self.run_one()
        self.assertEqual(events, replay)
        starts = [e['payload'] for e in events if e['type'] == 'step_started']
        for start in starts:
            if start['artifact'] == 'formatting.py':
                self.assertEqual(start['depends_on']['versions'], {})
            elif start['artifact'] == 'client.py':
                self.assertEqual(set(start['depends_on']['versions']), {'api_contract.json'})

    def test_direct_message_runtime_does_not_read_audit_log(self):
        """AC-12: M is a real baseline, not L with a different label."""
        async def exercise():
            log = EventLog(':memory:')
            original_read = log.read
            def forbidden(*args):
                raise AssertionError('M must not use audit log for coordination')
            log.read = forbidden
            with tempfile.TemporaryDirectory() as folder:
                try:
                    row = await run_repair(log, RepairD4(), 'message', 'M', 'H',
                        ArtifactStore(Path(folder), APIRepairDomain.plan['owners']))
                    self.assertEqual(row['completed_artifacts'], 4)
                    self.assertEqual(original_read('message')[-1]['type'], 'run_finished')
                finally:
                    log.close()
        asyncio.run(exercise())

    def test_fault_and_timeout_abort_each_arm_and_cleanup(self):
        """AC-09: generator failure and hung model never leave sibling tasks alive."""
        async def exercise(arm, kind):
            log = EventLog(':memory:')
            domain = RepairD4()
            async def broken(*args):
                if kind == 'fault':
                    raise RuntimeError('injected')
                await asyncio.Event().wait()
            domain.generate_artifact = broken
            with tempfile.TemporaryDirectory() as folder:
                try:
                    with self.assertRaises(RuntimeError if kind == 'fault' else asyncio.TimeoutError):
                        await run_repair(log, domain, 'bad', arm, 'H',
                            ArtifactStore(Path(folder), domain.plan['owners']), timeout_s=.02)
                    self.assertEqual(log.read('bad')[-1]['type'], 'run_interrupted')
                    self.assertNotIn('run_finished', [e['type'] for e in log.read('bad')])
                    self.assertFalse([t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()])
                finally:
                    log.close()
        for arm in ('S','E','M','L'):
            for kind in ('fault','timeout'):
                with self.subTest(arm=arm, kind=kind):
                    asyncio.run(exercise(arm,kind))

    def test_late_candidate_is_rebased_within_remaining_repair_limit(self):
        """AC-06: change the base while validation is suspended; old base cannot publish."""
        async def exercise():
            log = EventLog(':memory:')
            domain = RepairD4()
            original = domain.validate_artifact
            newer_seq = []
            with tempfile.TemporaryDirectory() as folder:
                store = ArtifactStore(Path(folder), domain.plan['owners'])
                async def interleave(artifact, value, ctx, files):
                    result = await original(artifact,value,ctx,files)
                    if artifact == 'client.py' and all(result.values()) and not newer_seq:
                        entry = store.put('newer', 'B', artifact, '# newer own version\n'+value)
                        submitted = log.append('late', 'artifact_submitted', dict(entry, command_id='newer'))
                        event = log.append('late', 'artifact_published', dict(entry, source_seq=submitted['seq'],
                            phase='latest', validated_fingerprint=ctx['depends_on']['fingerprint']))
                        newer_seq.append(event['seq'])
                    return result
                domain.validate_artifact = interleave
                try:
                    row = await run_repair(log,domain,'late','L','H',store)
                    self.assertEqual(row['completed_artifacts'],4)
                    events = log.read('late')
                    self.assertTrue(any(e['type']=='repair_resolved' and e['payload']['outcome']=='stale_base' for e in events))
                    regenerated = [ctx for a,ctx,r in domain.requests if a=='client.py' and r][-1]
                    self.assertTrue(regenerated['current'].startswith('# newer own version'))
                    self.assertEqual(project_artifacts(events)['client.py']['supersedes_seq'],newer_seq[0])
                finally:
                    log.close()
        asyncio.run(exercise())


if __name__ == '__main__':
    unittest.main()
