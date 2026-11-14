"""006 bounded repair protocol. Domain supplies artifacts, fingerprints and checks."""

import asyncio
import copy
import hashlib
import json
from pathlib import Path
import time

from intentlog.domain import ValidationError
from intentlog.log import canonical_json


def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


class ArtifactStore:
    def __init__(self, root, owners):
        self.root, self.owners = Path(root), dict(owners)
        self.commands = {}

    def put(self, command, owner, artifact, content):
        if artifact not in self.owners or self.owners[artifact] != owner or Path(artifact).name != artifact:
            raise ValueError('artifact permission denied')
        encoded = content if isinstance(content, str) else canonical_json(content)
        if len(encoded.encode()) > 16384:
            raise ValueError('artifact exceeds size limit')
        entry = {'artifact': artifact, 'hash': digest(content), 'owner': owner,
                 'content_type': 'text' if isinstance(content, str) else 'json'}
        if command in self.commands:
            if self.commands[command] != entry:
                raise ValueError('command identity mismatch')
            return entry
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / (entry['hash'] + '.artifact')
        if path.is_symlink():
            raise ValueError('artifact symlink forbidden')
        if not path.exists():
            with path.open('x') as handle:
                handle.write(encoded)
        self.commands[command] = entry
        return entry

    def get(self, entry):
        data = (self.root / (entry['hash'] + '.artifact')).read_text()
        value = data if entry['content_type'] == 'text' else json.loads(data)
        if digest(value) != entry['hash']:
            raise ValueError('artifact hash mismatch')
        return value


def project_artifacts(events):
    state = {}
    for event in events:
        if event['type'] == 'artifact_published':
            state[event['payload']['artifact']] = dict(event['payload'], seq=event['seq'])
    return state


async def run_repair(log, domain, run_id, arm, scenario, store, timer=time.monotonic, timeout_s=600):
    if arm not in ('S', 'E', 'M', 'L') or scenario not in ('H', 'N') or log.latest_seq(run_id):
        raise ValueError('invalid or existing repair run')
    plan = domain.plan
    producer = plan['producer']
    begin = timer()
    memory, cursors, notices = {}, {}, asyncio.Queue()
    repairs, failures, request_count = {}, set(), 0
    seen_impacts = set()
    consumer_started, producer_done = asyncio.Event(), asyncio.Event()
    tasks = []

    def emit(kind, payload):
        event = log.append(run_id, kind, payload)
        if kind == 'artifact_published':
            memory[payload['artifact']] = dict(payload, seq=event['seq'])
            if arm == 'M' and payload['artifact'] == producer and payload.get('phase') != 'initial':
                notices.put_nowait(event)
        return event

    def state():
        return copy.deepcopy(memory) if arm == 'M' else project_artifacts(log.read(run_id))

    def contents(snapshot=None):
        return {a: store.get(e) for a, e in (snapshot if snapshot is not None else state()).items()}

    def context(artifact, frozen=None):
        current = state() if frozen is None else copy.deepcopy(frozen)
        if frozen is not None:
            owner = plan['owners'][artifact]
            current.update({a: e for a, e in state().items() if plan['owners'][a] == owner})
        files = contents(current)
        return {'scenario': scenario, 'contract': files[producer], 'files': files,
                'based_on_seq': log.latest_seq(run_id),
                'base_seq': current.get(artifact, {}).get('seq'),
                'depends_on': {'fingerprint': domain.fingerprint(artifact, files),
                               'versions': {a: e['seq'] for a, e in current.items()
                                            if a in plan['dependencies'][artifact]}}}

    def feedback(artifact, old_context):
        owner = plan['owners'][artifact]
        snapshot = state()
        new = context(artifact)
        changed = old_context['depends_on']['fingerprint'] != new['depends_on']['fingerprint']
        after = cursors.get(owner, 0)
        through = log.latest_seq(run_id)
        if arm == 'L':
            updates = [e['seq'] for e in log.read(run_id) if after < e['seq'] <= through
                       and e['type'] == 'artifact_published'
                       and e['payload']['artifact'] in plan['dependencies'][artifact]]
        elif arm == 'M':
            updates = []
            while not notices.empty():
                updates.append(notices.get_nowait()['seq'])
        else:
            updates = []
        cursors[owner] = through
        data = {'worker_id': owner, 'artifact': artifact, 'from_seq': after,
                'through_seq': through, 'change_seqs': updates, 'changed': changed,
                'old_fingerprint': old_context['depends_on']['fingerprint'],
                'new_fingerprint': new['depends_on']['fingerprint']}
        key = (artifact, data['old_fingerprint'], data['new_fingerprint'])
        if changed and key not in seen_impacts:
            emit('impact_recorded', data)
            seen_impacts.add(key)
        return data

    async def generate(artifact, ctx, repair=False, attempt=0):
        nonlocal request_count
        if request_count >= 12:
            raise RuntimeError('logical request cap reached')
        request_count += 1
        owner = plan['owners'][artifact]
        command = '{}/{}/{}'.format(owner, artifact, attempt)
        ctx['command_id'] = command
        payload = {'worker_id': owner, 'artifact': artifact, 'command_id': command,
                   'attempt': attempt, 'repair': repair, 'based_on_seq': ctx['based_on_seq'],
                   'depends_on': ctx['depends_on'], 'context_hash': digest(ctx)}
        if ctx.get('feedback'):
            emit('feedback_delivered', dict(ctx['feedback'], command_id=command))
        emit('step_started', payload)
        started = timer()
        try:
            value = await asyncio.wait_for(domain.generate_artifact(artifact, ctx, repair), timeout_s)
            entry = store.put(command, owner, artifact, value)
        except (ValidationError, ValueError):
            emit('step_failed', dict(payload, reason='invalid_artifact', elapsed_s=timer()-started))
            return None, None
        event = emit('artifact_submitted', dict(entry, command_id=command,
                    based_on_seq=ctx['based_on_seq'], depends_on=ctx['depends_on'],
                    base_seq=ctx.get('base_seq'), elapsed_s=timer()-started))
        return value, event

    async def validate(artifact, value, ctx, phase):
        start = timer()
        if value is None:
            result = {'artifact.structure': False}
        else:
            result = await asyncio.wait_for(domain.validate_artifact(artifact, value, ctx, ctx['files']), timeout_s)
        emit('validation_recorded', {'artifact': artifact, 'worker_id': plan['owners'][artifact],
             'phase': phase, 'hash': digest(value), 'depends_on': ctx['depends_on'],
             'tests': result, 'elapsed_s': timer()-start})
        return result

    async def finish(artifact, value, event, original, latest=True, producer_mode=False):
        max_repairs = 1 if producer_mode else 2
        ctx = original
        while True:
            ctx = context(artifact) if latest else copy.deepcopy(original)
            info = feedback(artifact, original) if arm in ('L', 'M') and not producer_mode else None
            checks = await validate(artifact, value, ctx, 'current' if latest else 'initial_snapshot')
            good = bool(checks) and all(checks.values())
            if good:
                current = state()
                current_files = contents(current)
                if latest and domain.fingerprint(artifact, current_files) != ctx['depends_on']['fingerprint']:
                    continue
                base = original.get('base_seq')
                actual_base = current.get(artifact, {}).get('seq')
                if actual_base != base:
                    emit('repair_resolved', {'artifact': artifact, 'outcome': 'stale_base'})
                    checks = {'artifact.stale_base': False}
                else:
                    prior = current.get(artifact, {})
                    if prior.get('hash') != event['payload']['hash']:
                        publish_started = timer()
                        emit('artifact_published', dict(event['payload'], source_seq=event['seq'],
                             phase='latest' if latest else 'initial_snapshot',
                             validated_fingerprint=ctx['depends_on']['fingerprint'],
                             supersedes_seq=actual_base))
                        emit('wait_recorded', {'worker_id': plan['owners'][artifact],
                             'category': 'publication', 'elapsed_s': timer()-publish_started})
                    if repairs.get(artifact):
                        emit('repair_resolved', {'artifact': artifact, 'outcome': 'repaired',
                             'attempts': repairs[artifact], 'hash': digest(value)})
                    elif info and info['changed']:
                        emit('repair_resolved', {'artifact': artifact, 'outcome': 'no_repair_needed'})
                    failures.discard(artifact)
                    return True
            count = repairs.get(artifact, 0)
            if count >= max_repairs:
                failures.add(artifact)
                emit('artifact_failed', {'artifact': artifact, 'worker_id': plan['owners'][artifact],
                     'reason': 'attempts_exhausted', 'attempts': count, 'tests': checks})
                return False
            count += 1
            repairs[artifact] = count
            ctx['current'] = contents().get(artifact, value) if 'artifact.stale_base' in checks else value
            ctx['base_seq'] = state().get(artifact, {}).get('seq')
            ctx['failed_tests'] = [k for k, v in checks.items() if not v]
            ctx['feedback'] = info or {'worker_id': plan['owners'][artifact], 'artifact': artifact,
                                      'changed': False, 'through_seq': log.latest_seq(run_id)}
            original['base_seq'] = ctx['base_seq']
            emit('repair_requested', {'artifact': artifact, 'worker_id': plan['owners'][artifact],
                 'attempt': count, 'base_seq': ctx['base_seq'], 'failed_tests': ctx['failed_tests']})
            value, event = await generate(artifact, ctx, True, count)

    async def producer_job():
        ctx = context(producer)
        value, event = await generate(producer, ctx)
        if arm != 'S':
            await consumer_started.wait()
        try:
            return await finish(producer, value, event, ctx, producer_mode=True)
        finally:
            producer_done.set()

    async def consumer_job(frozen):
        for index, artifact in enumerate(plan['consumer']):
            ctx = context(artifact, frozen if arm == 'E' else None)
            if index == 0:
                consumer_started.set()
            value, event = await generate(artifact, ctx)
            if arm != 'S' and index == 0:
                wait = timer()
                await producer_done.wait()
                emit('wait_recorded', {'worker_id': plan['owners'][artifact], 'category': 'barrier',
                                      'elapsed_s': timer()-wait})
            await finish(artifact, value, event, ctx, latest=arm != 'E')

    async def independent_job():
        for artifact in plan['independent']:
            ctx = context(artifact)
            value, event = await generate(artifact, ctx)
            await finish(artifact, value, event, ctx)

    emit('run_started', {'protocol': 'live-local-repair-v1', 'arm': arm, 'scenario': scenario,
         'owners': plan['owners'], 'target_roles': len(set(plan['owners'].values())),
         'target_artifacts': len(plan['owners'])})
    entry = store.put('initial', plan['owners'][producer], producer, domain.initial())
    emit('artifact_published', dict(entry, phase='initial', supersedes_seq=None))
    frozen = state()
    try:
        if arm == 'S':
            ok = await producer_job()
            if ok:
                await consumer_job(frozen)
                await independent_job()
        else:
            tasks = [asyncio.create_task(fn()) for fn in
                     (producer_job, lambda: consumer_job(frozen), independent_job)]
            await asyncio.gather(*tasks)
        initial_checks = await domain.evaluate(contents(), scenario)
        emit('evaluation_recorded', {'phase': 'before_final_repair', 'tests': initial_checks})
        if arm == 'E':
            for artifact in plan['consumer']:
                current = state()
                if artifact in current:
                    value = store.get(current[artifact])
                    event = next(e for e in log.read(run_id) if e['seq'] == current[artifact]['source_seq'])
                    ctx = context(artifact)
                    ctx['base_seq'] = current[artifact]['seq']
                    await finish(artifact, value, event, ctx)
        final_checks = await domain.evaluate(contents(), scenario)
        emit('evaluation_recorded', {'phase': 'final', 'tests': final_checks})
        completed = {a for a, checks in final_checks.items() if checks and all(checks.values())}
        owners = set(plan['owners'].values())
        completed_roles = sum(all(a in completed for a, owner in plan['owners'].items() if owner == role)
                              for role in owners)
        row = {'arm': arm, 'scenario': scenario, 'completed_roles': completed_roles,
               'target_roles': len(owners), 'completed_artifacts': len(completed),
               'target_artifacts': len(plan['owners']), 'failed_artifacts': len(plan['owners'])-len(completed),
               'test_passed': sum(sum(c.values()) for c in final_checks.values()),
               'test_failed': sum(sum(not v for v in c.values()) for c in final_checks.values()),
               'repairs': sum(v for k, v in repairs.items() if k != producer),
               'producer_corrections': repairs.get(producer, 0), 'logical_calls': request_count,
               'elapsed_s': timer()-begin}
        emit('run_finished', row)
        return row
    except BaseException as error:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        emit('run_interrupted', {'reason': type(error).__name__, 'logical_calls': request_count})
        raise
