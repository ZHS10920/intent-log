"""013 AC-01–08. Real local Git, disposable fixture workspaces, no GUI or model."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from examples.orca_daily.project import Rejected, bind, profile
from examples.orca_daily.session import Session
from examples.orca_daily.trial import edit, fixture, git
from intentlog.log import EventLog


class Binding(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.host = fixture(self.root)
        self.config = profile('demo', self.root / 'A')
        self.pick = {r: r for r in 'ABC'}

    def preview(self):
        return bind(self.config, self.host, self.pick)

    def test_ac01_only_explicit_local_unique_clean_repos(self):
        before = self.preview()
        self.assertEqual(before['roles']['B']['branch'], 'codex/trial-B')
        self.assertEqual(set(bind(self.config, self.host, dict(A='A', B='B'))['roles']), {'A', 'B'})
        row = self.host['workspaces'][1]
        for change in [
            dict(hostId='ssh:x'),
            dict(projectId='other'),
            dict(branch='wrong'),
            dict(path=str(self.root / 'C')),
            dict(kind='folder'),
        ]:
            with patch.dict(row, change), self.assertRaises(Rejected):
                self.preview()
        with patch.dict(self.host, truncated=True), self.assertRaises(Rejected):
            self.preview()
        with patch.dict(self.pick, B='A'), self.assertRaises(Rejected):
            self.preview()
        with patch.dict(self.config, command='untrusted'), self.assertRaises(Rejected):
            self.preview()
        with patch.dict(self.config['paths'], B=['../log.py']), self.assertRaises(Rejected):
            self.preview()
        self.assertEqual(self.preview(), before)

    def test_ac05_ordinary_edit_not_admitted_and_cross_owner_refused(self):
        p = self.root / 'B' / 'intentlog/log.py'
        p.write_text(p.read_text() + '\n')
        with self.assertRaises(Rejected):
            self.preview()
        git(self.root / 'B', 'commit', '-qam', 'outside')
        with self.assertRaises(Rejected):
            self.preview()
        git(self.root / 'B', 'revert', '--no-edit', 'HEAD')
        with self.assertRaises(Rejected):
            self.preview()

    def test_ac05_link_replacement_and_forged_suite(self):
        with patch.dict(self.config, suite_hash='0' * 64), self.assertRaises(Rejected):
            self.preview()
        p = self.root / 'B' / 'intentlog/coordinator.py'
        p.unlink()
        p.symlink_to('log.py')
        git(self.root / 'B', 'commit', '-qam', 'link')
        with self.assertRaises(Rejected):
            self.preview()


class Protocol(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        host = fixture(self.root)
        self.plan = bind(profile('demo', self.root / 'A'), host, dict(A='A', B='B'))
        self.log = EventLog(':memory:')
        self.addCleanup(self.log.close)
        self.checked = asyncio.Event()
        self.block = asyncio.Event()
        self.s = Session(self.log, 'test', self.plan, self.validate)
        self.task = asyncio.create_task(self.s.run())
        self.addAsyncCleanup(self.stop)
        await asyncio.wait_for(self.s.ready.wait(), 5)

    async def stop(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)

    async def validate(self, role, files):
        if role == 'all':
            self.checked.set()
            await self.block.wait()
        return []

    def send(self, r, op='sync', **fields):
        return self.s.request(r, op, **fields)

    def deliver(self, r, basis):
        self.send(r, 'ack', basis=basis)
        return self.send(r, 'deliver', basis=basis, commit=git(self.root / r, 'rev-parse', 'HEAD'))

    async def test_ac02_original_basis_replay_and_wrong_owner(self):
        b = self.send('B')
        self.assertEqual(self.send('B'), b)
        with self.assertRaises(Rejected):
            self.deliver('A', b['basis'])
        self.assertNotIn('repair', b)
        self.assertFalse(self.s.deliveries)
        result = self.deliver('B', b['basis'])
        self.assertEqual(result, self.deliver('B', b['basis']))
        with self.assertRaises(Rejected):
            self.send('B', 'deliver', basis=b['basis'], commit='0' * 40)
        with self.assertRaises(Rejected):
            self.send('B', 'wait', ticket='other')
        self.assertEqual(len([e for e in self.log.read('test') if e['type'] == 'delivery_received']), 1)

    async def test_ac05_stale_integration_and_one_terminal(self):
        for role in 'BA':
            self.deliver(role, self.send(role)['basis'])
        await asyncio.wait_for(self.checked.wait(), 5)
        edit(self.root / 'B', 'compatible')
        self.block.set()
        await asyncio.gather(self.task, return_exceptions=True)
        terminal = [e for e in self.log.read('test') if e['type'] == 'run_finished']
        self.assertEqual(len(terminal), 1)
        self.assertNotEqual(terminal[0]['payload']['status'], 'complete')
        with self.assertRaises(Rejected):
            self.send('A')

    async def test_ac06_cancel_and_late_delivery(self):
        original = self.send('B')
        await self.stop()
        with self.assertRaises(Rejected):
            self.deliver('B', original['basis'])
        self.assertEqual(self.log.read('test')[-1]['payload']['status'], 'interrupted')


class Isolation(unittest.TestCase):
    def test_ac05_fixed_projection_checks_distinguish_api_migration(self):
        from examples.orca_daily.suite import Suite

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            host = fixture(root)
            plan = bind(profile('demo', root / 'A'), host, dict(A='A', B='B', C='C'))
            suite = Suite(plan)
            suite.preflight()
            edit(root / 'A', 'migrate')
            delta = {n: (root / 'A' / n).read_text() for n in plan['paths']['A']}
            self.assertEqual(suite.check('A', delta), [])
            self.assertEqual(suite.check('B', delta), ['caller.C1'])
            edit(root / 'B', 'repair')
            delta.update({n: (root / 'B' / n).read_text() for n in plan['paths']['B']})
            self.assertEqual(suite.check('all', delta), [])


class Trial(unittest.TestCase):
    def test_ac03_ac04_ac07_ac08_two_tool_processes_both_orders(self):
        from examples.orca_daily.trial import exercise

        for order in ['early', 'late']:
            with self.subTest(order=order):
                result = exercise(order)
                self.assertEqual(result['status'], 'complete')
                self.assertEqual(result['repairs'], 1)
                self.assertEqual(result['launches'], 0)
                self.assertEqual(result['claims'], 1)


class Limits(unittest.IsolatedAsyncioTestCase):
    async def test_ac06_expired_lease_and_heartbeat_never_submit_work(self):
        from examples.orca_daily.host import lease

        reader = asyncio.StreamReader()
        reader.feed_data(b'ping\n')
        self.assertEqual(await lease(reader, timeout=0.01), 'lease_expired')
        reader.feed_eof()
        self.assertEqual(await lease(reader), 'host_lost')

    async def test_ac06_archive_read_only_and_no_implicit_recovery(self):
        from examples.orca_daily.host import archive

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(archive(folder)['status'], 'idle')
            file = folder / 'old.sqlite'
            log = EventLog(file)
            log.append('old', 'run_started', dict(base='abc', roles=['A', 'B']))
            log.close()
            before = file.read_bytes()
            self.assertEqual(archive(folder)['status'], 'unknown')
            self.assertEqual(before, file.read_bytes())

    async def test_ac07_unexpected_executable_fails_closed(self):
        import subprocess

        from examples.orca_daily.trial import allowed_processes

        with allowed_processes() as calls:
            with self.assertRaises(AssertionError):
                subprocess.Popen(['/nonexistent/orca-app'])
            self.assertEqual(calls, ['/nonexistent/orca-app'])

    async def test_ac06_unclean_shutdown_keeps_success_unconfirmed(self):
        from examples.orca_daily.host import archive

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            log = EventLog(folder / 'old.sqlite')
            log.append('old', 'run_started', dict(base='abc', roles=['A', 'B']))
            log.append('old', 'run_finished', dict(status='complete'))
            log.close()
            (folder / 'active.json').write_text('{"run":"old"}')
            self.assertEqual(archive(folder)['status'], 'unknown')

    async def test_ac04_wait_keeps_same_ticket_without_inference_or_resubmission(self):
        from examples.orca_daily.tool import call

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / 'active.json').write_text('{"run":"run"}')
            with (
                patch('examples.orca_daily.tool.home', return_value=folder),
                patch('examples.orca_daily.tool.identify', return_value=dict(run='run')),
                patch('examples.orca_daily.tool.time.monotonic', return_value=10),
                patch(
                    'examples.orca_daily.tool.exchange',
                    side_effect=[
                        dict(status='received', ticket='same'),
                        dict(status='waiting', ticket='same'),
                        dict(status='repair', basis='fresh'),
                    ],
                ) as exchange,
            ):
                self.assertEqual(call('deliver', {})['basis'], 'fresh')
                self.assertEqual(
                    [c.args[2] for c in exchange.call_args_list], ['deliver', 'wait', 'wait']
                )
                self.assertEqual(exchange.call_args.args[3], dict(ticket='same'))
