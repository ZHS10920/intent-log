"""012 AC-08b/c/d/e. Synthetic CLI and provider faults, no network."""

import asyncio
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from experiments.orca_gateway import Budget, Gateway, Refused, usage_cost
from experiments.orca_live import freeze, receipt, validate_result
from intentlog.log import EventLog


class BudgetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.log = EventLog(':memory:', clock=lambda: 0)
        self.addCleanup(self.log.close)
        self.b = Budget(self.log, 'natural')

    async def test_wait_then_recheck_combined_limit(self):
        ids = [await self.b.reserve(a) for a in 'ABC']
        fourth = asyncio.create_task(self.b.reserve('B2'))
        await asyncio.sleep(0)
        self.assertFalse(fourth.done())
        self.b.settle(ids[0], dict(input_tokens=123, output_tokens=20))
        await asyncio.wait_for(fourth, 1)
        with self.assertRaises(Refused):
            await self.b.reserve('B')
        with self.assertRaises(Refused):
            Budget(self.log, 'delayed')  # Unknown holds cannot be reused after restart.

    async def test_counts_retries_and_actual_usage(self):
        for _ in range(6):
            i = await self.b.reserve('B')
            self.b.settle(i, dict(input_tokens=10, cache_read_input_tokens=90, output_tokens=1))
        self.assertEqual(self.b.spent, 6 * 208)
        with self.assertRaises(Refused):
            await self.b.reserve('B')
        self.assertEqual(Budget(self.log, 'delayed').spent, 6 * 208)
        for bad in [
            {},
            dict(input_tokens=-1, output_tokens=1),
            dict(input_tokens=True, output_tokens=1),
        ]:
            with self.assertRaises(Refused):
                usage_cost(bad)

    async def test_no_more_requests_after_unknown(self):
        i = await self.b.reserve('A')
        with self.assertRaises(Refused):
            self.b.settle(i, None)
        with self.assertRaises(Refused):
            await self.b.reserve('C')
        self.assertEqual(self.b.held, 5242880)

    async def test_drop_or_partial_stream_stops_budget(self):
        def lost(_):
            raise ConnectionError('secret')

        gate = Gateway(self.b, lost)
        key = gate.register('A', 'task', {'api_contract.json'})
        request = dict(
            model='deepseek-flash',
            tools=[dict(name='Write')],
            messages=[dict(role='user', content='task')],
        )
        with self.assertRaises(Refused):
            await gate.invoke(key, dict(request, tools=[dict(name='Bash')]))
        with self.assertRaises(Refused):
            await gate.invoke('wrong', request)
        self.assertFalse(self.b.held)
        with self.assertRaises(Refused):
            await gate.invoke(key, request)
        self.assertTrue(self.b.held)
        self.assertNotIn('secret', json.dumps(self.log.read('natural')))


class FileTests(unittest.TestCase):
    def test_exact_set_digest_and_no_links(self):
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            target = d / 'client.py'
            original = b'# exact\r\n'
            target.write_bytes(original)
            frozen = freeze(d, {'client.py'})
            self.assertEqual(frozen, {'client.py': original})
            (d / 'extra').write_bytes(b'')
            with self.assertRaises(Refused):
                freeze(d, {'client.py'})
            target.unlink()
            target.symlink_to(d / 'extra')
            with self.assertRaises(Refused):
                freeze(d, {'client.py', 'extra'})
            target.unlink()
            os.link(d / 'extra', target)
            with self.assertRaises(Refused):
                freeze(d, {'client.py', 'extra'})

    def test_wrong_completion_or_tamper_cannot_commit(self):
        done = receipt('A', '1' * 64)
        for data in [dict(code=1, done=done), dict(code=0, done='forged')]:
            with self.assertRaises(Refused):
                validate_result(data, done, {'x': b'data'})
        with self.assertRaises(Refused):
            validate_result(dict(code=0, done=done, hashes={'x': '0' * 64}), done, {'x': b'data'})


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_ac08e_frozen_bytes_only_and_cleanup_before_integration(self):
        from unittest.mock import patch

        from domains.d2_api import APIRepairDomain
        from examples.api_migration import FORMATTER, consumer_files
        from examples.orca_delivery import prepare
        from examples.orca_run import coordinate

        domain = APIRepairDomain(None, None)
        data = {
            'A': {'api_contract.json': json.dumps(domain.expected('H'))},
            'B': consumer_files(domain.initial()),
            'C': {'formatting.py': FORMATTER},
        }

        class Executor:
            async def __call__(self, task, assignment):
                return {
                    n: (v if isinstance(v, str) else json.dumps(v)).encode()
                    for n, v in data[task.owner].items()
                }

            async def audit(self):
                raise Refused('missing_exit')

        log = EventLog(':memory:')
        self.addCleanup(log.close)
        with (
            TemporaryDirectory() as tmp,
            patch('examples.orca_run.Sandbox.selfcheck'),
            patch('examples.orca_run.evaluate', return_value=[]),
        ):
            root = Path(tmp).resolve() / 'sample'
            prepare(root)
            with self.assertRaises(Refused):
                await coordinate(root, log, 'test', 'natural', 1, executor=Executor())
            rows = log.read('test')
            self.assertEqual(
                [e['payload']['committer'] for e in rows if e['type'] == 'delivery_received'],
                ['adapter'] * 3,
            )
            self.assertNotIn('integration_checked', [e['type'] for e in rows])
            self.assertEqual(rows[-1]['payload']['status'], 'interrupted')


class LiveControls(unittest.IsolatedAsyncioTestCase):
    async def test_no_replay_or_unconditional_delayed(self):
        from experiments.orca_live import authorize

        log = EventLog(':memory:')
        self.addCleanup(log.close)
        with self.assertRaises(Refused):
            authorize(log, 'delayed')
        log.append('rounds', 'opened', dict(mode='natural', run='abc'))
        for mode in ['natural', 'delayed']:
            with self.assertRaises(Refused):
                authorize(log, mode)
        log.append('rounds', 'closed', dict(mode='natural', clean=True, repair=True, run='abc'))
        with self.assertRaises(Refused):
            authorize(log, 'delayed')

    async def test_no_cli_metadata_and_no_injection(self):
        gate = Gateway(None, None)
        job = gate.jobs[gate.register('A', 'synthetic', {'x'})]
        body = gate.payload(
            job,
            dict(
                model='deepseek-flash',
                tools=[dict(name='Write')],
                messages=[
                    dict(role='user', content='local-private synthetic'),
                    dict(role='system', content='private'),
                ],
            ),
        )
        self.assertNotIn('private', json.dumps(body))
        with self.assertRaises(Refused):
            gate.payload(job, dict(model='deepseek-flash', messages=[dict(role='user', content='bad')]))

    async def test_ac08c_revoked_while_waiting_never_reserves_or_sends(self):
        log = EventLog(':memory:')
        self.addCleanup(log.close)
        budget = Budget(log, 'run')
        held = [await budget.reserve(role) for role in 'ABC']
        sent = []
        gate = Gateway(budget, sent.append)
        key = gate.register('B2', 'task', {'x'})
        request = dict(
            model='deepseek-flash',
            tools=[dict(name='Write')],
            messages=[dict(role='user', content='task')],
        )
        waiting = asyncio.create_task(gate.invoke(key, request))
        await asyncio.sleep(0)
        gate.revoke(key)
        budget.settle(held[0], dict(input_tokens=1, output_tokens=1))
        with self.assertRaises(Refused):
            await waiting
        self.assertEqual(sent, [])
        self.assertEqual(set(budget.pending), set(held[1:]))

    async def test_ac08b_force_missing_file_and_oversize(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaises(Refused):
                freeze(Path(tmp), {'client.py'})
            (Path(tmp) / 'client.py').write_bytes(b'x' * 16385)
            with self.assertRaises(Refused):
                freeze(Path(tmp), {'client.py'})

    async def test_ac08e_controlled_only_if_natural_clean_and_no_repair(self):
        from experiments.orca_live import authorize

        log = EventLog(':memory:')
        self.addCleanup(log.close)
        log.append('rounds', 'opened', dict(mode='natural', run='abc'))
        log.append('rounds', 'closed', dict(mode='natural', clean=True, repair=False, run='abc'))
        authorize(log, 'delayed')
        log.append('rounds', 'opened', dict(mode='delayed', run='def'))
        with self.assertRaises(Refused):
            authorize(log, 'delayed')

    async def test_ac08e_delayed_holds_only_the_migration_until_b_is_published(self):
        from unittest.mock import patch

        from examples.orca_delivery import prepare
        from examples.orca_run import coordinate
        from experiments.orca_live import task_body
        from experiments.orca_offline import respond

        class Offline:
            async def __call__(self, task, assignment):
                role = 'B2' if 'failed_checks' in assignment['payload'] else task.owner
                text, _, _ = task_body(task, assignment, role)
                result = respond(dict(model='mock', messages=[dict(content=text)]))
                return {
                    b['input']['file_path']: b['input']['content'].encode() for b in result['content']
                }

            async def audit(self):
                pass

        def checks(sandbox, contract, files):
            if (
                contract['query_parameter'] == 'state'
                and 'client.py' in files
                and 'settled' not in files['client.py']
            ):
                return ['client.paid']
            return []

        log = EventLog(':memory:')
        self.addCleanup(log.close)
        with (
            TemporaryDirectory() as tmp,
            patch('examples.orca_run.Sandbox.selfcheck'),
            patch('examples.orca_run.evaluate', checks),
        ):
            root = Path(tmp).resolve() / 'sample'
            prepare(root)
            end = await asyncio.wait_for(
                coordinate(root, log, 'late-test', 'delayed', 1, executor=Offline()), 20
            )
            self.assertEqual(end['payload']['status'], 'complete')
            rows = log.read('late-test')
            publications = [
                r['seq']
                for r in rows
                if r['type'] == 'bundle_published' and r['payload']['owner'] == 'B'
            ]
            self.assertEqual(len(publications), 2)
            upstream = next(r['seq'] for r in rows if r['type'] == 'upstream_published')
            self.assertLess(publications[0], upstream)
            self.assertLess(upstream, publications[1])
            repair = [
                r for r in rows if r['type'] == 'attempt_assigned' and 'failed_checks' in r['payload']
            ]
            self.assertEqual([r['payload']['remaining'] for r in repair], [0])
