"""012 AC-08b–e. Frozen synthetic tasks and supervised deliveries."""

import argparse
import asyncio
import fcntl
import hashlib
import json
import os
import secrets
import shutil
import time
from pathlib import Path

from examples.orca_compare import read_blob
from examples.orca_delivery import CONTRACT
from examples.orca_orders import git
from examples.orca_run import coordinate
from experiments.orca_gateway import (
    LIMIT,
    MODEL,
    Budget,
    Gateway,
    Refused,
    check,
    deepseek,
)
from experiments.orca_isolation import selfcheck
from experiments.orca_probe import validate
from experiments.orca_probe_run import (
    KEY,
    PLUGIN,
    alive,
    orca,
    preflight,
    terminal_audit,
)
from intentlog.log import EventLog


def sha(data):
    return hashlib.sha256(data).hexdigest()


def receipt(attempt, digest):
    return 'DONE ' + attempt + ' ' + digest


def freeze(folder, paths):
    check(not folder.is_symlink() and {p.name for p in folder.iterdir()} == set(paths), 'wrong_files')
    files = {}
    for name in paths:
        p = folder / name
        check(
            not p.is_symlink()
            and p.is_file()
            and p.stat().st_nlink == 1
            and 0 < p.stat().st_size <= 16384,
            'invalid_file',
        )
        files[name] = p.read_bytes()
        files[name].decode()
    return files


def validate_result(reply, done, files):
    check(
        reply.get('code') == 0
        and reply.get('done') == done
        and reply.get('hashes') == {k: sha(v) for k, v in files.items()},
        'invalid_receipt',
    )


def authorize(log, mode):
    rows = log.read('rounds')
    check(not any(r['payload']['mode'] == mode for r in rows), 'already_attempted')
    if mode == 'delayed':
        check(
            rows
            and rows[-1]['type'] == 'closed'
            and rows[-1]['payload']['clean']
            and rows[-1]['payload']['mode'] == 'natural'
            and not rows[-1]['payload']['repair'],
            'delayed_not_authorized',
        )


INSTRUCTIONS = {
    'A': (
        'Migrate api_contract.json. Change query_parameter to state and status_map values '
        'for paid and pending to settled and open respectively. Set description exactly to '
        '"Order query contract: migration completed." Keep every other field unchanged.'
    ),
    'B': (
        'Implement client.py defining build_query(status) returning a dict with exactly method, '
        'path, query. query is a dict mapping the contract query_parameter to the mapped status. '
        'Only paid and pending are valid, otherwise raise ValueError. Write examples.json as a '
        'JSON array of exactly two objects with input_status and request (the returned dict), '
        'one for paid and one for pending. Use the attached contract for both files.'
    ),
    'C': (
        'Implement formatting.py defining format_orders(records). Each order has string id and '
        'integer amount_cents. Return lines of "id: 12.34" using amount_cents/100 with two '
        'decimal places. Preserve order, join with newline, no trailing newline, empty returns "".'
    ),
}


def task_body(task, assignment, role):
    job = assignment['payload']
    refs = {**job.get('files', {}), CONTRACT: job['dependency']}
    inputs = {n: read_blob(task.path, task.base, n) for n in refs}
    check({n: sha(v) for n, v in inputs.items()} == refs, 'material_changed')
    content = {n: v.decode() for n, v in inputs.items()}
    if role == 'C':
        content = {
            CONTRACT: json.dumps({'response_schema': json.loads(content[CONTRACT])['response_schema']})
        }
    manifest = dict(
        role=role, inputs=content, paths=task.allowed, requirements=INSTRUCTIONS[task.owner]
    )
    if role == 'B2':
        manifest.update(
            failed_checks=job['failed_checks'],
            remaining_repairs=job['remaining'],
            repair='Replace both files to conform to the updated contract.',
        )
    digest = sha(json.dumps(manifest, sort_keys=True).encode())
    done = receipt(role, digest)
    text = json.dumps(
        dict(
            assignment=manifest,
            receipt=done,
            instructions=(
                'Use Write once per file with the exact relative filename. Provide complete UTF-8 content. '
                'Python 3.9, no imports, no I/O or tests. After successful writes reply ONLY with the '
                'literal value of receipt, without quotes or markdown.'
            ),
        ),
        sort_keys=True,
    )
    return text, done, refs


async def read(reader):
    raw = await reader.readline()
    check(raw and len(raw) <= 4096, 'missing_receipt')
    return json.loads(raw)


class Live:
    def __init__(self, root, project, run, log, gate, mode):
        self.root, self.project, self.run, self.log, self.gate, self.mode = (
            root,
            project,
            run,
            log,
            gate,
            mode,
        )
        self.claims = {}
        self.sessions = {}
        self.closed = set()
        self.marker = (root / 'fallback').read_bytes()
        self.start = time.monotonic()
        self.loaded = False
        self.processes = {}
        self.gate.guard = self.check_active

    def check_active(self, role=None):
        check(time.monotonic() - self.start < 600, 'deadline')
        check(not (self.root / (self.run + '.cancel')).exists(), 'cancelled')
        check(alive(self.host) and (self.root / 'probe.sock').exists(), 'host_lost')
        check(not self.gate.errors, 'gateway_stopped')
        if role:
            check(
                role in self.sessions
                and alive(self.sessions[role]['pid'])
                and role in self.processes
                and alive(self.processes[role]),
                'lost_session',
            )

    def record(self, kind, **payload):
        self.log.append(self.run, kind, payload)
        print(kind, payload.get('role', ''), payload.get('reason', ''), flush=True)

    async def accept(self, reader, writer):
        try:
            msg = await asyncio.wait_for(read(reader), 3)
            check(set(msg) == {'v', 'pid', 'challenge'} and msg['v'] == 1, 'invalid_claim')
            pid = msg['pid']
            check(type(pid) is int and pid > 1 and pid not in self.claims, 'duplicate_claim')
            self.claims[pid] = (msg['challenge'], reader, writer)
        except Exception:
            writer.close()

    async def request(self, op, role):
        data = json.dumps(dict(run=self.run, op=op, attempt=role))
        reply = await asyncio.to_thread(orca, 'plugin', 'dev', 'request', KEY, 'probe', '--data', data)
        return reply['result']

    async def discover(self, role):
        while True:
            await asyncio.to_thread(orca, 'worktree', 'list', '--repo', 'name:Orders')
            if (await self.request('available', role))['available']:
                return
            await asyncio.sleep(0.4)

    async def associate(self, role, task):
        state = await self.request('launch', role)
        while state['status'] == 'waiting' or (state['status'] == 'matched' and not state['ack']):
            await asyncio.sleep(0.15)
            state = await self.request('status', role)
        check(
            validate(state, role, str(task.path))
            and alive(state['pid'])
            and state['hookWorkspace'] in (self.project + '::' + str(task.path), state['workspace']),
            'association_' + state['status'],
        )
        check(
            all(
                state[k] != other[k]
                for other in self.sessions.values()
                for k in ('pid', 'host', 'workspace')
            ),
            'reused_identity',
        )
        self.sessions[role] = state
        while state['pid'] not in self.claims:
            await asyncio.sleep(0.05)
        challenge, reader, writer = self.claims[state['pid']]
        check(secrets.compare_digest(challenge, state.pop('challenge')), 'wrong_challenge')
        self.record('identity_matched', role=role, **state)
        return reader, writer

    async def retire(self, role, pid, writer):
        if writer:
            writer.close()
        state = self.sessions.get(role)
        if state:
            for _ in range(70):
                if not alive(state['pid']) and (not pid or not alive(-pid)):
                    break
                await asyncio.sleep(0.1)
        exited = bool(state and not alive(state['pid']) and (not pid or not alive(-pid)))
        try:
            result = (
                await self.request('finish' if writer else 'cancel', role) if alive(self.host) else {}
            )
            closed = result.get('closed') is True
        except Exception:
            closed = False
        self.record('exit_checked', role=role, exited=exited, closed=closed)
        check(exited and closed, 'cleanup_unknown')
        self.closed.add(role)

    async def __call__(self, task, assignment):
        job = assignment['payload']
        role = 'B2' if 'failed_checks' in job else task.owner
        work = self.root / 'jobs' / role / 'work'
        work.mkdir(parents=True)
        (work.parent / 'empty').mkdir()
        text, done, refs = task_body(task, assignment, role)
        digest = sha(text.encode())
        (self.root / (self.run + '-' + role + '.base')).write_text(task.base)
        await asyncio.wait_for(self.discover(role), 30)
        self.record(
            'launch_requested',
            role=role,
            assignment_seq=assignment['seq'],
            digest=digest,
            attempt=task.name,
            command_id=job['command_id'],
            base=task.base,
            timeout_s=180,
        )
        writer = pid = key = None
        try:
            reader, writer = await asyncio.wait_for(self.associate(role, task), 20)
            key = self.gate.register(role, text, task.allowed)
            packet = dict(role=role, task=text, receipt=done, digest=digest, key=key, port=self.port)
            writer.write((json.dumps(packet) + '\n').encode())
            check(await asyncio.wait_for(read(reader), 5) == dict(received=digest), 'wrong_manifest')
            self.record(
                'materials_received',
                role=role,
                attempt=task.name,
                files=refs,
                assignment_seq=assignment['seq'],
                digest=digest,
            )
            writer.write(b'start\n')
            pid = (await asyncio.wait_for(read(reader), 5))['started']
            check(type(pid) is int and pid > 1 and os.getpgid(pid) == pid, 'cli_pid')
            self.processes[role] = pid
            self.record('cli_started', role=role, pid=pid)
            reply = await asyncio.wait_for(read(reader), 185)
            self.record(
                'cli_exited',
                role=role,
                code=reply['code'],
                stdout_size=reply['stdout_size'],
                stderr_size=reply['stderr_size'],
            )
            files = freeze(work, task.allowed)
            validate_result(reply, done, files)
            grant = self.gate.jobs[key]
            check(grant['writes'] == set(files) and key not in self.gate.active, 'missing_tool_receipt')
            check(not any(p.is_file() for p in (work.parent / 'empty').rglob('*')), 'scratch_residue')
            self.record('candidate_frozen', role=role, digest=digest, files=reply['hashes'])
        except BaseException as exc:
            self.gate.budget.stop()
            self.record('attempt_stopped', role=role, reason=reason(exc))
            raise
        finally:
            self.gate.revoke(key)
            retire = asyncio.create_task(self.retire(role, pid, writer))
            try:
                await asyncio.shield(retire)
            except asyncio.CancelledError:
                await retire
                raise
        self.check_active()
        check(not self.gate.budget.stopped, 'revoked')
        return files

    async def audit(self):
        gate = self.gate
        check(
            self.closed == set(self.sessions)
            and not gate.jobs
            and not gate.active
            and not gate.budget.pending
            and not gate.budget.stopped
            and not gate.errors
            and self.marker == (self.root / 'fallback').read_bytes(),
            'unconfirmed_execution',
        )
        terminals = await asyncio.to_thread(orca, 'terminal', 'list')
        audit = terminal_audit(
            terminals['terminals'],
            {s['cwd'] for s in self.sessions.values()},
            {s['host'] for s in self.sessions.values()},
        )
        check(not terminals['truncated'] and not audit['remaining'], 'terminal_unknown')
        self.check_active()
        self.record('cleanup_verified', requests=gate.budget.counts, manual_edits=0, **audit)


def reason(exc):
    return str(exc) if isinstance(exc, Refused) else type(exc).__name__


def project(lab, status):
    rows = lab.log.read(lab.run)
    budget = lab.gate.budget
    lines = [
        '本地模拟 · 无外发'
        if lab.mode == 'offline'
        else f'{MODEL} · 累计费用上界 {budget.spent / 1e6:.6f} 元 · 预留 {budget.held / 1e6:.6f} 元'
    ]
    for event in rows:
        p = event['payload']
        if event['type'] == 'materials_received':
            lines.append(p['role'] + ' · 输入 ' + p['digest'][:10])
        if event['type'] == 'delivery_received':
            lines.append(p['owner'] + ' · 提交 ' + p['commit'][:10])
        if event['type'] == 'exit_checked':
            lines.append(p['role'] + (' · 已退出' if p['exited'] and p['closed'] else ' · 待核查'))
        if event['type'] in ('bundle_checked', 'published_bundle_rechecked', 'integration_checked'):
            label = p.get('owner', '联合')
            lines.append(
                label
                + ' · '
                + ('检查失败 · ' + ', '.join(p['failed_checks']) if p['failed_checks'] else '检查通过')
            )
        if event['type'] == 'cli_started':
            lines.append(p['role'] + ' · 进程 ' + str(p['pid']))
        if event['type'] == 'attempt_stopped':
            lines.append(p['role'] + ' · 停止 · ' + p['reason'])
    for role, count in budget.counts.items():
        lines.append(f'{role} · {count} 次请求')
    target = lab.root / (lab.run + '.view')
    temp = target.with_suffix('.tmp')
    temp.write_text(
        json.dumps(dict(run=lab.run, status=status, lines=lines, at=int(time.time() * 1000)))
    )
    temp.replace(target)


async def supervise(lab, host):
    root, run, gate = lab.root, lab.run, lab.gate
    lab.host = host
    lab.port = await gate.start()
    selfcheck(root, lab.port)
    shutil.copyfile(Path(__file__).with_name('orca_agent_child.py'), root / 'agent_child.py')
    server = await asyncio.start_unix_server(lab.accept, str(root / 'agent.sock'), limit=4096)
    config = dict(
        run=run,
        scenario='claude',
        project=lab.project,
        attempts=['A', 'B', 'C', 'B2'],
        expires=int(time.time() * 1000) + 600000,
    )
    (root / 'round.json').write_text(json.dumps(config))
    project(lab, 'running')
    task = None
    status = 'unknown'
    try:
        await asyncio.to_thread(orca, 'plugin', 'dev', 'load', str(PLUGIN))
        lab.loaded = True
        check(await lab.request('ready', 'A') == {'run': run}, 'worker')
        task = asyncio.create_task(
            coordinate(
                root / 'sample',
                lab.log,
                run,
                'natural' if lab.mode == 'offline' else lab.mode,
                1,
                executor=lab,
            )
        )
        while not task.done():
            await asyncio.wait([task], timeout=0.25)
            if task.done():
                break
            project(lab, 'running')
            lab.check_active()
        status = task.result()['payload']['status']
    finally:
        gate.budget.stop()
        server.close()
        if task and not task.done():
            task.cancel()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        for _, _, writer in lab.claims.values():
            writer.close()
        await gate.close()
        await server.wait_closed()
        (root / 'agent.sock').unlink(missing_ok=True)
        if gate.budget.pending or lab.closed != set(lab.sessions):
            status = 'unknown'
        project(lab, status)
        print(
            'result',
            status,
            'requests',
            gate.budget.counts,
            'gateway',
            gate.errors[:6],
            'micro_cny',
            gate.budget.spent,
            'held',
            gate.budget.held,
            flush=True,
        )
        if lab.loaded and alive(host):
            await asyncio.to_thread(orca, 'plugin', 'dev', 'unload', str(PLUGIN))
            lab.loaded = False
            (root / 'round.json').write_text(json.dumps(dict(config, attempts=[], scenario='report')))
    return status


def main(mode, key):
    root, project_id, host = preflight()
    base = PLUGIN.parents[1] / 'artifacts/orca-012-live'
    base.mkdir(exist_ok=True, parents=True)
    with (base / 'experiment.lock').open('a') as lock, (root / 'supervisor.lock').open('a') as local:
        for handle in (lock, local):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check(
            git(root / 'sample/Orders', 'rev-list', '--all', '--count').strip() == b'1'
            and not (root / 'jobs').exists(),
            'fresh_sample_required',
        )
        offline = mode == 'offline'
        if offline:
            from experiments.orca_offline import respond

            send = respond
        else:
            check(key and (base / 'offline.sqlite').is_file(), 'preflight_required')
            trial = EventLog(base / 'offline.sqlite')
            try:
                rounds = trial.read('rounds')
                check(
                    rounds
                    and rounds[-1]['type'] == 'closed'
                    and rounds[-1]['payload']['clean']
                    and rounds[-1]['payload']['repair']
                    and rounds[-1]['payload']['status'] == 'complete',
                    'offline_required',
                )
            finally:
                trial.close()
            send = deepseek(key)
        run = secrets.token_hex(8)
        log = EventLog(base / ('offline.sqlite' if offline else 'events.sqlite'))
        if not offline:
            authorize(log, mode)
        gate = Gateway(Budget(log, run), send)
        lab = Live(root, project_id, run, log, gate, mode)
        log.append(
            'rounds',
            'opened',
            dict(
                run=run,
                mode=mode,
                model='mock' if offline else MODEL,
                limit=0 if offline else LIMIT,
                sample=root.name,
                version='012 v0.2',
                expires=time.time() + 600,
                host=host,
                cli='2.1.345',
            ),
        )
        print('run', run, mode, flush=True)
        try:
            status = asyncio.run(supervise(lab, host))
            repair = any(e['type'] == 'repair_started' for e in log.read(run))
            clean = not lab.loaded and not gate.budget.held and status in ('complete', 'incomplete')
            log.append(
                'rounds',
                'closed',
                dict(
                    run=run,
                    mode=mode,
                    clean=clean,
                    status=status,
                    repair=repair,
                    elapsed_s=round(time.monotonic() - lab.start, 2),
                ),
            )
            check(clean, 'cleanup_unknown')
            if offline:
                check(
                    status == 'complete' and repair and lab.closed == {'A', 'B', 'C', 'B2'},
                    'offline_failed',
                )

        except BaseException as exc:
            log.append('rounds', 'halted', dict(run=run, mode=mode, reason=reason(exc)))
            raise
        finally:
            log.close()


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['offline', 'natural', 'delayed'])
    mode = parser.parse_args().mode
    try:
        main(mode, os.environ.pop('DEEPSEEK_API_KEY', None))
    except BaseException as exc:
        if mode == 'offline':
            import traceback

            print([(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(exc.__traceback__)])
        raise SystemExit('Stopped: ' + reason(exc)) from None
