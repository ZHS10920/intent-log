"""013 AC-08 offline fixture. The only writer of disposable trial branches."""

import subprocess
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = '3435c1e5bf3ff3aaa96ee9572b26d95021c8cea4'


def git(path, *args):
    return (
        subprocess.run(
            [
                '/usr/bin/git',
                '-c',
                'core.hooksPath=/dev/null',
                '-c',
                'user.name=Offline trial',
                '-c',
                'user.email=trial@example.invalid',
                *args,
            ],
            cwd=path,
            env=dict(
                PATH='/usr/bin:/bin',
                GIT_CONFIG_GLOBAL='/dev/null',
                GIT_CONFIG_NOSYSTEM='1',
                GIT_ALLOW_PROTOCOL='file',
                GIT_TERMINAL_PROMPT='0',
            ),
            check=True,
            capture_output=True,
            timeout=15,
        )
        .stdout.decode()
        .strip()
    )


def fixture(root):
    # Entire repository and worktree administration are confined to the test fixture.
    git(root, 'clone', '-q', '--local', '--no-hardlinks', '--no-checkout', str(ROOT), 'A')
    git(root / 'A', 'switch', '-qc', 'codex/trial-A', BASE)
    for role in 'BC':
        git(root / 'A', 'worktree', 'add', '-qb', 'codex/trial-' + role, str(root / role), BASE)
    return dict(
        truncated=False,
        workspaces=[
            dict(
                id=r,
                branch='codex/trial-' + r,
                hostId='local',
                kind='worktree',
                projectId='demo',
                path=str(root / r),
            )
            for r in 'ABC'
        ],
    )


def edit(path, change):
    def replace(name, old, new):
        f = path / name
        source = f.read_text()
        assert old in source
        f.write_text(source.replace(old, new))

    if change == 'migrate':
        for name in ('intentlog/log.py', 'tests/test_log.py'):
            replace(name, 'upto_seq', 'through_seq')
    elif change == 'repair':
        replace('intentlog/coordinator.py', 'upto_seq=', 'through_seq=')
    elif change == 'broken':
        replace('intentlog/coordinator.py', 'upto_seq=', 'wrong_key=')
    elif change == 'budget':
        replace(
            'tests/test_budget.py',
            'class BudgetTests(unittest.TestCase):',
            """class BudgetTests(unittest.TestCase):
    def test_exact_limit(self):
        require_budget(Decimal("2"), scan_limit=Decimal("2"), run_estimates=[Decimal("2")], run_limit=Decimal("2"))
""",
        )
    else:
        target = 'intentlog/log.py' if path.name == 'A' else 'intentlog/coordinator.py'
        with (path / target).open('a') as f:
            f.write('\n# Compatible documentation update.\n')
    git(path, 'commit', '-qam', change)
    return git(path, 'rev-parse', 'HEAD')


@contextmanager
def allowed_processes():
    """Restrict the fixture driver to Git, the coordinator and client commands."""
    import shutil
    from unittest.mock import patch

    calls = []
    real = subprocess.Popen

    def checked(cmd, *args, **options):
        calls.append(cmd[0])
        if cmd[0] not in (
            '/usr/bin/git',
            '/usr/bin/python3',
            str(ROOT / 'bin/intent-log'),
            shutil.which('node'),
        ) or options.get('shell'):
            raise AssertionError('unexpected process')
        return real(cmd, *args, **options)

    with patch('subprocess.Popen', checked):
        yield calls


def exercise(mode, *, worker=False):
    """Separate CLI processes and a synthetic Host. Never runs the Orca executable."""
    import json
    import secrets
    import select
    import shutil
    import tempfile
    import time

    from intentlog.log import EventLog

    from .project import bind, digest, profile
    from .tool import encode

    with tempfile.TemporaryDirectory(dir='/private/tmp') as temp, allowed_processes() as calls:
        root = Path(temp).resolve()
        host = fixture(root)
        home = root / '.intent-log'
        home.mkdir(mode=0o700)
        config = profile('demo', root / 'A')
        (home / 'projects.json').write_text(json.dumps(config))
        pick = {r: r for r in 'ABC'}
        plan = bind(config, host, pick)
        run = secrets.token_hex(8)
        env = dict(HOME=str(root), PATH='/usr/bin:/bin')
        command = (
            [shutil.which('node'), str(Path(__file__).with_name('trial-worker.mjs'))]
            if worker
            else [
                '/usr/bin/python3',
                '-IB',
                '-c',
                "import sys,runpy;sys.path.insert(0,sys.argv[1]);runpy.run_module('examples.orca_daily.host',run_name='__main__')",
                str(ROOT),
            ]
        )
        server = subprocess.Popen(command, env=env, stdin=-1, stdout=-1, bufsize=0)
        tools = []

        def start(r, *args, terminal=None):
            p = subprocess.Popen(
                [str(ROOT / 'bin/intent-log'), *args],
                cwd=root / r,
                env=dict(env, ORCA_TERMINAL_HANDLE=terminal or 'terminal-' + r),
                stdout=-1,
            )
            tools.append(p)
            return p

        def reply(p):
            return json.loads(p.communicate(timeout=15)[0])

        def invoke(r, *args, **kw):
            return reply(start(r, *args, **kw))

        def deliver(role, basis, commit, *extra):
            return start(role, 'deliver', '--basis', basis, '--commit', commit, *extra)

        def wait_for(condition):
            end = time.monotonic() + 16
            while time.monotonic() < end:
                if not select.select([server.stdout], [], [], 0.25)[0]:
                    continue
                raw = server.stdout.readline()
                assert raw, 'worker disconnected'
                state = json.loads(raw)
                if condition(state):
                    return state
                assert state['status'] == 'running', state
            raise TimeoutError('offline coordination')

        def finish():
            return wait_for(lambda s: s['status'] != 'running')

        try:
            server.stdin.write(
                encode(
                    dict(op='start', project='demo', run=run, host=host, pick=pick, digest=digest(plan))
                )
            )
            server.stdin.flush()
            wait_for(lambda s: s.get('roles', {}).get('B') == '未签到')
            assert invoke('B', 'sync')['owner'] == 'B'
            assert invoke('B', 'sync', terminal='someone-else')['reason'] == 'claimed_elsewhere'
            bases = {r: invoke(r, 'sync')['basis'] for r in 'ABC'}
            if mode == 'cancel':
                server.stdin.write(b'cancel\n')
                server.stdin.flush()
            elif mode == 'disconnect':
                server.stdin.close()
            else:
                a = edit(root / 'A', 'compatible' if mode == 'compatible' else 'migrate')
                b = edit(root / 'B', 'broken' if mode == 'broken' else 'compatible')
                c = edit(root / 'C', 'budget')
                assert reply(deliver('C', bases['C'], c))['status'] == 'passed'
                if mode in ('late', 'offline', 'unclaimed'):
                    args = ['--no-wait'] if mode in ('offline', 'unclaimed') else []
                    original = deliver('B', bases['B'], b, *args)
                    if mode in ('offline', 'unclaimed'):
                        assert reply(original)['status'] == 'received'
                    wait_for(lambda s: s['roles']['B'] == '已通过')
                assert reply(deliver('A', bases['A'], a))['status'] == 'published'
                if mode not in ('late', 'offline', 'unclaimed'):
                    original = deliver('B', bases['B'], b)
                if mode in ('offline', 'unclaimed'):
                    wait_for(lambda s: s['roles']['B'] == '修复待领取')
                    if mode == 'unclaimed':
                        server.stdin.write(b'cancel\n')
                        server.stdin.flush()
                    else:
                        original = start('B', 'wait', '--ticket', bases['B'])
                result = reply(original) if mode != 'unclaimed' else None
                if mode in ('early', 'late', 'offline'):
                    assert result['status'] == 'repair' and result['commit'] == b, result
                    assert result['failed_checks'] == ['caller.C1'] and result['remaining'] == 0
                    assert invoke('B', 'sync') == result
                    fixed = edit(root / 'B', 'repair')
                    out = reply(deliver('B', result['basis'], fixed))
                    assert out['status'] == 'complete', out
                elif mode == 'unclaimed':
                    assert result is None
                elif mode == 'compatible':
                    assert result['status'] == 'complete', result
                else:
                    assert result['status'] == 'incomplete', result
            state = finish()
            assert server.wait(timeout=6) == 0
            assert not (home / 'active.json').exists() and not list(home.glob('*.key'))
            run = state['run']
            log = EventLog(home / (run + '.sqlite'))
            try:
                rows = log.read(run)
            finally:
                log.close()
            events = [r['type'] for r in rows]
            assert events.count('run_finished') == 1 and events[-1] == 'run_finished'
            assert not list(home.glob('*.sock')) and all(p.poll() is not None for p in tools)
            assert 'through_seq' not in json.dumps(rows)
            assert state['status'] == {
                'cancel': 'interrupted',
                'disconnect': 'interrupted',
                'unclaimed': 'interrupted',
                'broken': 'incomplete',
            }.get(mode, 'complete')
            assert state['repairs'] == int(mode in ('early', 'late', 'offline', 'unclaimed'))
            assert events.count('repair_claimed') == (0 if mode == 'unclaimed' else state['repairs'])
            for role, commit in state['commits'].items():
                assert git(root / role, 'status', '--porcelain') == ''
                assert git(root / role, 'rev-parse', 'HEAD') == commit
            if state['status'] == 'complete':
                assert state['failed'] == []
            if mode == 'broken':
                assert state['reason'] == 'failed_on_original_basis'
            assert 'checkpoint_delivered' not in events
            if mode in ('early', 'late', 'offline'):
                assert (
                    'candidate_basis_checked' if mode == 'early' else 'published_bundle_rechecked'
                ) in events
            return dict(
                mode=mode,
                worker=worker,
                run=run,
                status=state['status'],
                repairs=state['repairs'],
                reason=state.get('reason'),
                claims=events.count('repair_claimed'),
                checks=state.get('failures', []),
                launches=sum(Path(c).name in ('Orca', 'open', 'orca') for c in calls),
                tools=len(tools),
                seq=state['seq'],
                commits=state['commits'],
                evaluation=state.get('evaluation'),
            )
        finally:
            server.stdin.close()
            if server.poll() is None:
                server.wait(timeout=15)
            server.stdout.close()
            for p in tools:
                if p.poll() is None:
                    p.terminate()
                p.wait()
                p.stdout.close()


if __name__ == '__main__':
    import json

    for scenario in (
        'early',
        'late',
        'compatible',
        'broken',
        'offline',
        'unclaimed',
        'cancel',
        'disconnect',
    ):
        print(
            json.dumps(exercise(scenario, worker=scenario in ('early', 'late', 'offline'))), flush=True
        )
