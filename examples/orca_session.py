"""012. One coordinator per worker session. The parent owns the input pipe."""
import asyncio
import fcntl
import json
import os
import re
import sys

from examples.orca_delivery import ROOT
from examples.orca_run import coordinate
from intentlog.log import EventLog

ARCHIVE = ROOT.with_name('orca-012-runs')
STEPS = {'attempt_assigned':'已分配', 'materials_received':'已收件', 'delivery_received':'已交回',
         'bundle_submitted':'校验中', 'bundle_rejected':'未通过', 'bundle_published':'已发布',
         'repair_started':'修复中', 'upstream_published':'已发布', 'migration_rejected':'迁移失败'}


def project(events):
    last = events[-1]
    setup = events[0]['payload']
    state = dict(run=last['run_id'], seq=last['seq'], mode=setup.get('mode'),
                 budget=setup.get('budget'), status='running', roles={}, commits={}, repairs=0)
    for event in events:
        kind, data = event['type'], event['payload']
        if kind in STEPS:
            state['roles'][data.get('owner','A')] = STEPS[kind]
        if kind == 'delivery_received':
            state['commits'][data['owner']] = data['commit']
        if kind == 'repair_started':
            state['repairs'] += 1
        if kind in ('bundle_rejected','published_bundle_rechecked') and data.get('failed_checks'):
            state['failures'] = data['failed_checks']
        if kind == 'migration_rejected':
            state['reason'] = 'invalid_migration'
        if kind == 'integration_checked':
            state['evaluation'] = event['seq']
            state['failed'] = data['failed_checks']
        if kind == 'integration_invalidated':
            state.pop('evaluation',None)
            state.pop('failed',None)
        if kind == 'run_finished':
            state['status'] = data['status']
            if data.get('reason'):
                state.setdefault('reason',data['reason'])
    return state


class SessionLog(EventLog):
    stopping = None

    def append(self, run_id, event_type, payload):
        if event_type == 'run_finished' and self.stopping:
            payload = dict(payload, status='interrupted', reason=self.stopping)
        row = super().append(run_id, event_type, payload)
        try:
            print(json.dumps(project(self.read(run_id)),ensure_ascii=False), flush=True)
        except BrokenPipeError:
            pass  # EOF on stdin stops work even if the parent lost both pipes.
        return row


async def supervise(log, message, fd, timeout=120):
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(coordinate(ROOT, log, **message))

    def stop(reason):
        if not task.done() and not getattr(log,'stopping',None):
            log.stopping = reason
            task.cancel()

    loop.add_reader(fd, stop, 'cancelled')
    timer = loop.call_later(timeout, stop, 'timeout')
    try:
        await task
    except (asyncio.CancelledError, Exception) as error:
        run = message['run']
        rows = log.read(run)
        if not rows or rows[-1]['type'] != 'run_finished':
            reason = getattr(log,'stopping',None) or type(error).__name__
            log.append(run, 'run_finished', dict(status='interrupted', reason=reason))
    finally:
        loop.remove_reader(fd)
        timer.cancel()


def main():
    message = json.loads(sys.stdin.buffer.readline(8192))
    run = message['run']
    if not re.fullmatch(r'[0-9]{13}-[a-f0-9]{16}',run):
        raise ValueError('invalid run')
    os.umask(0o077)
    if ARCHIVE.resolve() != ARCHIVE or ROOT.resolve() != ROOT:
        raise ValueError('unexpected sample directory')
    ARCHIVE.mkdir(exist_ok=True)
    with (ARCHIVE/'coordinator.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        folder = ARCHIVE/run
        folder.mkdir()
        log = SessionLog(folder/'events.sqlite')
        try:
            asyncio.run(supervise(log,message,sys.stdin.fileno()))
        finally:
            log.close()


if __name__ == '__main__':
    main()
