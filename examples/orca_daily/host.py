"""Orca worker bridge. One private socket, one lock and one SQLite writer per run."""

import asyncio
import fcntl
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

from intentlog.log import EventLog

from .project import Rejected, bind, digest, require, sha
from .session import Session, project
from .suite import Suite
from .existing import SUITE, ExistingSuite, Oracle
from .tool import encode, home


def emit(state):
    sys.stdout.buffer.write(encode(state))
    sys.stdout.buffer.flush()


def failure(error):
    return str(error) if isinstance(error, Rejected) else type(error).__name__


def archive(folder):
    files = sorted(folder.glob('*.sqlite'), key=lambda p: p.stat().st_mtime_ns)
    if not files:
        return project([])
    latest = files[-1]
    db = sqlite3.connect(latest.as_uri() + '?mode=ro', uri=True)
    try:
        rows = [
            dict(run_id=latest.stem, seq=n, type=t, payload=json.loads(p))
            for n, t, p in db.execute(
                'SELECT seq,type,payload FROM events WHERE run_id=? ORDER BY seq', (latest.stem,)
            )
        ]
        result = project(rows)
        if not rows or rows[-1]['type'] != 'run_finished' or (folder / 'active.json').exists():
            result.update(status='unknown', run=latest.stem)
        return result
    finally:
        db.close()


def configs(folder):
    path = folder / 'projects.json'
    if not path.exists():
        return []
    require(
        path.is_file()
        and not path.is_symlink()
        and path.stat().st_uid == os.getuid()
        and not path.stat().st_mode & 0o022
        and path.stat().st_size <= 65536,
        'unsafe_profile',
    )
    data = json.loads(path.read_text())
    return data if isinstance(data, list) else [data]


def preview(folder, message):
    matches = [p for p in configs(folder) if p['project'] == message['project']]
    require(len(matches) == 1, 'profile_required')
    plan = bind(matches[0], message['host'], message['pick'])
    for role in plan['roles'].values():
        require(Path(role['path']) not in folder.parents, 'profile_in_workspace')
    return plan


class Channel:
    def __init__(self, s):
        self.s = s
        self.claims = {}
        self.clients = set()

    async def answer(self, reader, writer):
        packet = json.loads(await asyncio.wait_for(reader.readline(), 5))
        role = packet['role']
        op = packet['op']
        fields = {'sync': set(), 'deliver': {'basis', 'commit'}, 'wait': {'ticket'}}
        require(
            op in fields
            and set(packet) == {'v', 'run', 'role', 'path', 'token', 'op'} | fields[op]
            and packet['v'] == 1
            and packet['run'] == self.s.id,
            'wrong_run',
        )
        require(
            role in self.s.plan['roles']
            and packet['path'] == self.s.plan['roles'][role]['path']
            and re.fullmatch('[0-9a-f]{64}', packet['token']),
            'wrong_workspace',
        )
        key = sha(packet['token'].encode())
        if op == 'sync':
            self.claims.setdefault(role, key)
        require(self.claims.get(role) == key, 'claimed_elsewhere')
        args = {k: packet[k] for k in fields[op]}
        require(all(isinstance(v, str) and len(v) <= 64 for v in args.values()), 'invalid_fields')
        if op == 'wait':
            require(self.s.valid_ticket(role, args['ticket']), 'wrong_ticket')
            until = time.monotonic() + 30
            while not self.s.ended:
                if reader.at_eof():
                    return
                result = self.s.request(role, op, **args)
                if result['status'] != 'waiting' or time.monotonic() >= until:
                    break
                await asyncio.sleep(0.15)
            else:
                result = self.s.outcome(role)
        else:
            result = self.s.request(role, op, **args)
        writer.write(encode(result))
        await writer.drain()
        if result['status'] in ('ready', 'repair'):
            ack = json.loads(await asyncio.wait_for(reader.readline(), 5))
            require(ack == dict(ack=result['basis']), 'wrong_ack')
            writer.write(encode(self.s.request(role, 'ack', basis=ack['ack'])))

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.clients.add(task)
        try:
            try:
                await self.answer(reader, writer)
            except Exception as exc:
                writer.write(encode(dict(status='refused', reason=failure(exc))))
            await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()
            self.clients.discard(task)


async def lease(reader, timeout=15):
    while True:
        try:
            signal = await asyncio.wait_for(reader.readline(), timeout)
        except asyncio.TimeoutError:
            return 'lease_expired'
        if signal != b'ping\n':
            return 'cancelled' if signal == b'cancel\n' else 'host_lost'


async def serve(folder, plan, run, reader, log, proof=None):
    existing = plan['suite'] == SUITE
    suite = ExistingSuite(plan) if existing else Suite(plan)
    monitor = asyncio.create_task(lease(reader))
    deadline = time.monotonic() + 7200

    def guard():
        require(not monitor.done(), monitor.result() if monitor.done() else 'host_lost')
        require(time.monotonic() < deadline, 'deadline')
        require(
            any(p == {k: v for k, v in plan.items() if k != 'roles'} for p in configs(folder)),
            'profile_changed',
        )

    s = Session(log, run, plan, suite.validate, guard, existing=suite if existing else None)
    channel = Channel(s)
    active = folder / 'active.json'
    path = folder / (run + '.sock')
    server = task = None
    try:
        baseline = asyncio.create_task(asyncio.to_thread(suite.preflight))
        await asyncio.wait([baseline, monitor], return_when=asyncio.FIRST_COMPLETED)
        if monitor.done():
            suite.cancel.set()
            await asyncio.gather(baseline, return_exceptions=True)
        else:
            baseline.result()
        if existing:
            require(suite.evidence()==proof,'evidence_changed')
        guard()
        server = await asyncio.start_unix_server(channel.handle, str(path), limit=4096)
        task = asyncio.create_task(s.run())
        await s.ready.wait()
        if task.done():
            task.result()
            raise Rejected('startup_failed')
        data = dict(run=run, paths={r: w['path'] for r, w in plan['roles'].items()})
        temp = folder / (run + '.tmp')
        temp.write_bytes(encode(data))
        temp.replace(active)
        seq = 0
        while not task.done():
            guard()
            if log.latest_seq(run) != seq:
                state = project(log.read(run))
                emit(state)
                seq = state['seq']
            await asyncio.wait([task, monitor], timeout=0.2, return_when=asyncio.FIRST_COMPLETED)
        task.result()
    except Exception as error:
        if not s.ended:
            s.event('check_stopped', reason=failure(error))
    finally:
        suite.cancel.set()
        monitor.cancel()
        if task and not task.done():
            task.cancel()
        await asyncio.gather(monitor, *([task] if task else []), return_exceptions=True)
        if not log.read(run) or log.read(run)[-1]['type'] != 'run_finished':
            log.append(run, 'run_finished', dict(status='interrupted', reason='startup'))
        if server:
            # Let callers already waiting obtain the terminal receipt.
            await asyncio.sleep(0.35)
            server.close()
            await server.wait_closed()
        for client in list(channel.clients):
            client.cancel()
        await asyncio.gather(*list(channel.clients), return_exceptions=True)
        for key in folder.glob(run + '-*.key'):
            key.unlink(missing_ok=True)
        active.unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        if existing:
            (folder / (run + '.checks.json')).write_text(json.dumps(
                dict(usage=suite.usage,retests=suite.retests)))
        emit(project(log.read(run)))


async def main():
    os.umask(0o077)
    reader = asyncio.StreamReader(limit=262144)
    await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin
    )
    message = json.loads(await asyncio.wait_for(reader.readline(), 8))
    op = message['op']
    folder = home(create=op == 'start')
    if op == 'status':
        return emit(archive(folder))
    if op == 'catalog':
        return emit(
            dict(profiles=[dict(project=c['project'], base=c['base'], suite=c.get('suite')) for c in configs(folder)])
        )
    plan = preview(folder, message)
    proof = message.get('proof')
    if op in ('preview','verifyTests'):
        extra = {}
        if plan['suite'] == SUITE:
            baseline = Oracle(plan['roles']['A']['path'])
            extra.update(testCount=len(baseline.ids), modules=sorted(baseline.base))
        if op == 'verifyTests':
            require(plan['suite']==SUITE and message.get('digest')==digest(plan),'preview_expired')
            checked = ExistingSuite(plan)
            await asyncio.to_thread(checked.preflight)
            require(preview(folder,message)==plan,'preview_expired')
            extra.update(verified=True,proof=checked.evidence(), edgeCount=len(checked.routes),
                         retests=checked.retests)
        return emit(
            dict(
                digest=digest(plan), **extra,
                paths=plan['paths'],
                base=plan['base'],
                heads={r: w['initial'] for r, w in plan['roles'].items()},
                suite=plan['suite'],
                routes=plan['routes'],
                tool=str(Path(__file__).resolve().parents[2] / 'bin/intent-log'),
            )
        )
    require(op == 'start' and message['digest'] == digest(plan), 'preview_expired')
    if plan['suite']==SUITE:
        require(isinstance(proof,str) and re.fullmatch('[0-9a-f]{64}',proof),'test_permission')
    run = message['run']
    require(re.fullmatch('[a-f0-9]{16}', run), 'run_id')
    with (folder / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not (folder / 'active.json').exists(), 'previous_unknown')
        db = folder / (run + '.sqlite')
        require(not db.exists(), 'run_exists')
        log = EventLog(db)
        try:
            await serve(folder, plan, run, reader, log, proof)
        finally:
            log.close()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except Exception as exc:
        emit(dict(status='refused', reason=failure(exc)))
