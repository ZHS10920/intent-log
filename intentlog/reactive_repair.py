"""007 finite owner loops, event-driven rechecks, and publication-frontier termination."""

import asyncio
import copy
import math
import time

from intentlog.domain import ValidationError
from intentlog.local_repair import digest, project_artifacts


class _Run:
    def __init__(self, log, domain, run_id, arm, scenario, store, schedule, timer, timeout_s):
        self.log, self.domain, self.run_id, self.arm = log, domain, run_id, arm
        self.scenario, self.store, self.schedule = scenario, store, schedule
        self.timer, self.timeout_s = timer, timeout_s
        self.plan = domain.plan
        self.producer = self.plan['producer']
        self.order = [self.producer] + self.plan['consumer'] + self.plan['independent']
        self.owners = list(dict.fromkeys(self.plan['owners'].values()))
        self.jobs = {owner: [a for a in self.order if self.plan['owners'][a] == owner] for owner in self.owners}
        self.positions = {owner: 0 for owner in self.owners}
        self.initial_done = {owner: asyncio.Event() for owner in self.owners}
        self.generating = {a: asyncio.Event() for a in self.order}
        self.published = {a: asyncio.Event() for a in self.order}
        self.wake = {owner: asyncio.Event() for owner in self.owners}
        self.busy = {owner: False for owner in self.owners}
        self.idle = {owner: False for owner in self.owners}
        self.changed = asyncio.Event()
        self.memory, self.messages, self.submitted = {}, [], {}
        self.cache, self.failed_keys, self.pending, self.attempts = {}, set(), {}, {}
        self.cursor = self.last_publication = self.logical_calls = 0
        self.repair_phase = arm != 'E'
        self.external_snapshot = None
        self.initial_done_seqs, self.first_reads = {}, {}
        self.reactivations = []
        self.tasks = []

    def emit(self, kind, payload):
        event = self.log.append(self.run_id, kind, payload)
        if kind == 'artifact_submitted':
            self.submitted[event['seq']] = event
        elif kind == 'artifact_published':
            self.memory[payload['artifact']] = dict(payload, seq=event['seq'])
            self.last_publication = event['seq']
            self.messages.append(event)
            if payload.get('phase') != 'initial':
                self.published[payload['artifact']].set()
        self.changed.set()
        return event

    def state(self):
        return copy.deepcopy(self.memory) if self.arm == 'M' else project_artifacts(self.log.read(self.run_id))

    def contents(self, state=None):
        return {a: self.store.get(p) for a, p in (self.state() if state is None else state).items()}

    def context(self, artifact):
        state = self.state()
        if self.arm == 'E' and not self.repair_phase and artifact in self.plan['consumer']:
            if self.external_snapshot is None:
                self.external_snapshot = copy.deepcopy(state[self.producer])
            state[self.producer] = copy.deepcopy(self.external_snapshot)
        files = self.contents(state)
        return {'scenario': self.scenario, 'contract': files[self.producer], 'files': files,
                'based_on_seq': self.log.latest_seq(self.run_id),
                'base_seq': state.get(artifact, {}).get('seq'),
                'depends_on': {'fingerprint': self.domain.fingerprint(artifact, files),
                   'versions': {a: p['seq'] for a, p in state.items() if a in self.plan['dependencies'][artifact]}}}

    def key(self, artifact, value, context):
        return artifact, digest(value), context['depends_on']['fingerprint']

    def handled(self, key):
        return (key in self.cache and all(self.cache[key].values())) or key in self.failed_keys

    def scan(self):
        if self.arm == 'E' and not self.repair_phase:
            return
        events = self.messages if self.arm == 'M' else self.log.read(self.run_id)
        fresh = [e for e in events if e['type'] == 'artifact_published' and e['seq'] > self.cursor]
        state = self.state()
        for artifact, entry in state.items():
            if artifact == self.producer:
                continue
            ctx = self.context(artifact)
            key = self.key(artifact, self.store.get(entry), ctx)
            causes = [e['seq'] for e in fresh if e['payload']['artifact'] in self.plan['dependencies'][artifact]]
            if not self.handled(key):
                before = self.pending.setdefault(artifact, set())
                new = set(causes) - before
                before.update(causes)
                if new:
                    self.emit('impact_recorded', {'artifact': artifact, 'worker_id': self.plan['owners'][artifact],
                         'change_seqs': sorted(new), 'current_seq': entry['seq'],
                         'new_fingerprint': ctx['depends_on']['fingerprint']})
                self.wake[self.plan['owners'][artifact]].set()
            else:
                self.pending.pop(artifact, None)
                if causes:
                    self.emit('dependency_unchanged', {'artifact': artifact, 'change_seqs': causes,
                         'hash': entry['hash'], 'fingerprint': ctx['depends_on']['fingerprint']})
        if fresh:
            self.cursor = max(e['seq'] for e in fresh)
            self.emit('change_consumed', {'through_publication_seq': self.cursor})
        if self.arm == 'M':
            self.messages = [e for e in self.messages if e['seq'] > self.cursor]

    async def hook(self, point, artifact):
        if self.schedule is not None:
            await self.schedule(point, artifact, self)

    async def generate(self, artifact, context, repair):
        if self.logical_calls >= 12:
            raise RuntimeError('007 logical request cap reached')
        self.logical_calls += 1
        owner = self.plan['owners'][artifact]
        attempt = self.attempts.get(artifact, 0)
        command = '{}/{}/{}'.format(owner, artifact, attempt)
        context['command_id'] = command
        if context.get('feedback'):
            self.emit('feedback_delivered', dict(context['feedback'], command_id=command))
        payload = {'worker_id': owner, 'artifact': artifact, 'command_id': command, 'attempt': attempt,
                   'repair': repair, 'based_on_seq': context['based_on_seq'],
                   'depends_on': context['depends_on'], 'context_hash': digest(context)}
        start = self.timer()
        self.emit('step_started', payload)
        self.first_reads.setdefault(artifact, context['based_on_seq'])
        self.generating[artifact].set()
        await self.hook('generate', artifact)
        try:
            value = await asyncio.wait_for(self.domain.generate_artifact(artifact, context, repair), self.timeout_s)
            entry = self.store.put(command, owner, artifact, value)
        except (ValidationError, ValueError):
            self.emit('step_failed', dict(payload, reason='invalid_artifact', elapsed_s=self.timer()-start))
            return None, None
        event = self.emit('artifact_submitted', dict(entry, command_id=command,
             based_on_seq=context['based_on_seq'], depends_on=context['depends_on'],
             base_seq=context['base_seq'], elapsed_s=self.timer()-start))
        return value, event

    async def check(self, artifact, value, context):
        key = self.key(artifact, value, context)
        cached = key in self.cache
        start = self.timer()
        if cached:
            checks = self.cache[key]
        elif value is None:
            checks = {'artifact.structure': False}
        else:
            checks = await asyncio.wait_for(self.domain.validate_artifact(artifact, value, context, context['files']), self.timeout_s)
        self.cache[key] = checks
        self.emit('validation_recorded', {'artifact': artifact, 'worker_id': self.plan['owners'][artifact],
             'hash': digest(value), 'depends_on': context['depends_on'], 'tests': checks,
             'cached': cached, 'phase': 'latest' if self.repair_phase else 'initial_snapshot',
             'elapsed_s': self.timer()-start})
        return checks

    async def process(self, artifact, original):
        owner = self.plan['owners'][artifact]
        attempts_before = self.attempts.get(artifact, 0)
        ctx = self.context(artifact)
        if original:
            value, source = await self.generate(artifact, ctx, False)
        else:
            entry = self.state()[artifact]
            value, source = self.store.get(entry), self.submitted[entry['source_seq']]
        base = ctx['base_seq']
        initial_dep = ctx['depends_on'] if original else source['payload']['depends_on']
        while True:
            self.scan()
            for upstream in self.plan['dependencies'][artifact]:
                if upstream in self.pending and self.plan['owners'][upstream] == owner:
                    self.emit('dependent_check_deferred', {'artifact': artifact, 'upstream': upstream,
                         'worker_id': owner, 'reason': 'upstream_requires_check'})
                    await self.process(upstream, original=False)
                    self.scan()
            ctx = self.context(artifact)
            checks = await self.check(artifact, value, ctx)
            if all(checks.values()):
                await self.hook('publish', artifact)
                fresh = self.context(artifact)
                if fresh['depends_on']['fingerprint'] != ctx['depends_on']['fingerprint']:
                    continue
                if fresh['base_seq'] != base:
                    self.emit('repair_resolved', {'artifact': artifact, 'outcome': 'stale_base'})
                    value = fresh['files'].get(artifact, value)
                    ctx = fresh
                    checks = {'artifact.stale_base': False}
                else:
                    prior = self.state().get(artifact, {})
                    if prior.get('hash') != source['payload']['hash']:
                        start = self.timer()
                        self.emit('artifact_published', dict(source['payload'], source_seq=source['seq'],
                             supersedes_seq=base, phase='latest' if self.repair_phase else 'initial_snapshot',
                             validated_fingerprint=ctx['depends_on']['fingerprint']))
                        self.emit('wait_recorded', {'worker_id': owner, 'category': 'publication',
                                                  'elapsed_s': self.timer()-start})
                    else:
                        self.emit('artifact_revalidated', {'artifact': artifact, 'current_seq': prior['seq'],
                             'hash': prior['hash'], 'depends_on': ctx['depends_on'], 'source_seq': source['seq']})
                    self.pending.pop(artifact, None)
                    if self.attempts.get(artifact, 0) > attempts_before:
                        self.emit('repair_resolved', {'artifact': artifact, 'outcome': 'repaired',
                             'attempts': self.attempts[artifact], 'hash': digest(value)})
                    elif not original:
                        self.emit('repair_resolved', {'artifact': artifact, 'outcome': 'no_repair_needed',
                             'hash': digest(value)})
                    return True
            maximum = 1 if artifact == self.producer else 2
            if self.attempts.get(artifact, 0) >= maximum:
                self.failed_keys.add(self.key(artifact, value, ctx))
                self.pending.pop(artifact, None)
                self.emit('artifact_failed', {'artifact': artifact, 'worker_id': owner,
                     'hash': digest(value), 'depends_on': ctx['depends_on'],
                     'reason': 'attempts_exhausted', 'attempts': self.attempts[artifact], 'tests': checks})
                return False
            self.attempts[artifact] = self.attempts.get(artifact, 0)+1
            ctx['current'], ctx['failed_tests'] = value, [k for k, v in checks.items() if not v]
            ctx['feedback'] = {'artifact': artifact, 'worker_id': owner,
                 'changed': initial_dep['fingerprint'] != ctx['depends_on']['fingerprint'],
                 'change_seqs': sorted(self.pending.get(artifact, set())),
                 'through_seq': ctx['based_on_seq'], 'old_fingerprint': initial_dep['fingerprint'],
                 'new_fingerprint': ctx['depends_on']['fingerprint']}
            self.emit('repair_requested', {'artifact': artifact, 'worker_id': owner,
                 'attempt': self.attempts[artifact], 'base_seq': ctx['base_seq'],
                 'failed_tests': ctx['failed_tests'], 'dependency_changed': ctx['feedback']['changed']})
            await self.hook('read_repair', artifact)
            base = ctx['base_seq']
            value, source = await self.generate(artifact, ctx, True)

    def eligible(self, owner):
        return self.arm != 'S' or all(self.initial_done[p].is_set() for p in self.owners[:self.owners.index(owner)])

    async def owner_loop(self, owner):
        while True:
            self.wake[owner].clear()
            self.scan()
            self.busy[owner] = False
            if self.eligible(owner):
                dirty = next((a for a in self.order if a in self.pending and self.plan['owners'][a] == owner), None)
                position = self.positions[owner]
                original = position < len(self.jobs[owner])
                artifact = dirty if dirty else self.jobs[owner][position] if original else None
                if artifact is not None:
                    self.busy[owner], self.idle[owner] = True, False
                    if dirty is None:
                        await self.hook('read', artifact)
                        self.scan()
                        if any(a in self.pending for a in self.jobs[owner]):
                            continue
                    elif self.initial_done[owner].is_set():
                        self.reactivations.append(owner)
                        self.emit('owner_reactivated', {'worker_id': owner, 'artifact': artifact,
                             'initial_done_seq': self.initial_done_seqs[owner],
                             'change_seqs': sorted(self.pending.get(artifact, set()))})
                    await self.process(artifact, original=dirty is None)
                    if dirty is None:
                        self.positions[owner] += 1
                        if self.positions[owner] == len(self.jobs[owner]):
                            event = self.emit('owner_initial_done', {'worker_id': owner})
                            self.initial_done_seqs[owner] = event['seq']
                            self.initial_done[owner].set()
                            for wake in self.wake.values():
                                wake.set()
                    continue
            self.idle[owner] = True
            self.changed.set()
            await self.wake[owner].wait()

    def quiet(self):
        return (all(e.is_set() for e in self.initial_done.values()) and all(self.idle.values())
                and not any(self.busy.values()) and not self.pending and self.cursor >= self.last_publication)

    async def execute(self):
        begin = self.timer()
        self.emit('run_started', {'protocol': 'live-local-repair-v2', 'arm': self.arm, 'scenario': self.scenario,
             'schedule': getattr(self.schedule, 'name', 'natural'), 'owners': self.plan['owners'],
             'timing_mode': getattr(self.schedule, 'mode', 'controlled' if self.schedule else 'natural'),
             'target_roles': len(self.owners), 'target_artifacts': len(self.order)})
        entry = self.store.put('initial', self.plan['owners'][self.producer], self.producer, self.domain.initial())
        self.emit('artifact_published', dict(entry, phase='initial', supersedes_seq=None))
        first_evaluation = False
        self.tasks = [asyncio.create_task(self.owner_loop(owner)) for owner in self.owners]
        for task in self.tasks:
            task.add_done_callback(lambda finished: self.changed.set())
        try:
            while True:
                self.changed.clear()
                for task in self.tasks:
                    if task.done():
                        task.result()
                        raise RuntimeError('007 owner loop ended unexpectedly')
                if self.arm == 'E' and not self.repair_phase and all(e.is_set() for e in self.initial_done.values()) and all(self.idle.values()):
                    initial = await self.domain.evaluate(self.contents(), self.scenario)
                    self.emit('evaluation_recorded', {'phase': 'first_round_end', 'tests': initial})
                    first_evaluation, self.repair_phase = True, True
                self.scan()
                if self.quiet():
                    frontier = self.last_publication
                    snapshot = self.contents()
                    if not first_evaluation:
                        initial = await self.domain.evaluate(snapshot, self.scenario)
                        self.emit('evaluation_recorded', {'phase': 'first_round_end', 'tests': initial})
                        first_evaluation = True
                    final = await self.domain.evaluate(snapshot, self.scenario)
                    self.emit('evaluation_recorded', {'phase': 'final', 'tests': final,
                         'through_publication_seq': frontier})
                    self.scan()
                    if frontier != self.last_publication or not self.quiet():
                        self.emit('evaluation_superseded', {'evaluated_frontier': frontier,
                             'current_frontier': self.last_publication})
                        continue
                    for task in self.tasks:
                        task.cancel()
                    await asyncio.gather(*self.tasks, return_exceptions=True)
                    if frontier != self.last_publication:
                        raise RuntimeError('007 publication during final cleanup')
                    passed = {a for a, checks in final.items() if checks and all(checks.values())}
                    roles = sum(all(a in passed for a in self.jobs[owner]) for owner in self.owners)
                    producer_entry = self.state()[self.producer]
                    producer_seq = producer_entry['seq']
                    consumer_owner = self.plan['owners'][self.plan['consumer'][0]]
                    read_seq = self.first_reads.get(self.plan['consumer'][0], -1)
                    done_seq = self.initial_done_seqs.get(consumer_owner, float('inf'))
                    exposure = ('no_valid_producer' if producer_entry.get('phase') == 'initial' else
                                'before_read' if producer_seq <= read_seq else
                                'after_consumer_done' if done_seq < producer_seq else 'during_consumer')
                    row = {'arm': self.arm, 'scenario': self.scenario,
                         'schedule': getattr(self.schedule, 'name', 'natural'),
                         'timing_mode': getattr(self.schedule, 'mode', 'controlled' if self.schedule else 'natural'),
                         'outcome': 'complete' if len(passed) == len(self.order) else 'incomplete',
                         'completed_roles': roles, 'target_roles': len(self.owners),
                         'completed_artifacts': len(passed), 'target_artifacts': len(self.order),
                         'failed_artifacts': len(self.order)-len(passed),
                         'test_passed': sum(sum(c.values()) for c in final.values()),
                         'test_failed': sum(sum(not v for v in c.values()) for c in final.values()),
                         'repairs': sum(v for a, v in self.attempts.items() if a != self.producer),
                         'producer_corrections': self.attempts.get(self.producer, 0),
                         'logical_calls': self.logical_calls, 'reactivation_jobs': len(self.reactivations),
                         'reactivated_owners': len(set(self.reactivations)), 'exposure': exposure,
                         'through_publication_seq': frontier, 'consumed_through_seq': self.cursor,
                         'elapsed_s': self.timer()-begin}
                    self.emit('run_finished', row)
                    return row
                await asyncio.wait_for(self.changed.wait(), self.timeout_s)
        except BaseException as error:
            for task in self.tasks:
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
            self.emit('run_interrupted', {'reason': type(error).__name__, 'logical_calls': self.logical_calls})
            raise


async def run_reactive(log, domain, run_id, arm, scenario, store, schedule=None, timer=time.monotonic, timeout_s=600):
    if (arm not in ('S', 'E', 'M', 'L') or scenario not in ('H', 'N')
            or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s)
            or timeout_s <= 0 or log.latest_seq(run_id)):
        raise ValueError('invalid or existing reactive run')
    return await _Run(log, domain, run_id, arm, scenario, store, schedule, timer, timeout_s).execute()
