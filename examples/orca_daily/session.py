"""013 AC-02–06. A single event loop owns the run. No Agent process control."""

import asyncio

from intentlog.bundle_publication import BundlePublisher
from intentlog.late_delivery import finish_after_delivery

from .project import (
    Rejected,
    digest,
    history,
    identity,
    read_files,
    require,
    sha,
    verify,
)
from .suite import signature


def project(rows):
    if not rows:
        return dict(status='idle', seq=0, run='')
    state = dict(
        status='running', seq=rows[-1]['seq'], run=rows[0]['run_id'], roles={}, commits={}, repairs=0
    )
    for row in rows:
        p = row['payload']
        event = row['type']
        r = p.get('owner')
        if event == 'run_started':
            state['roles'] = {owner: '未签到' for owner in p['roles']}
            state['base'] = p['base']
        elif event == 'materials_issued':
            state['roles'][r] = '材料已发出'
        elif event == 'tool_acknowledged':
            state['roles'][r] = '已签到' if not p['repair'] else '已领取修复'
        elif event == 'delivery_received':
            state['roles'][r] = '已收件'
            state['commits'][r] = p['commit']
        elif event == 'upstream_published':
            state['roles']['A'] = '已发布'
        elif event in ('bundle_published', 'bundle_confirmed'):
            state['roles'][r] = '已通过'
        elif event == 'candidate_basis_checked':
            state['basisPassed'] = not p['failed_checks']
        elif event == 'repair_started':
            kind = p.get('reason', 'combination_only')
            state.update(repairs=1, repairKind=kind, basisPassed=kind == 'combination_only')
            state['roles'][r] = '修复待领取'
        elif event == 'repair_claimed':
            state['roles'][r] = '修复已发出'
        elif event == 'run_finished':
            state['status'] = p['status']
            if 'reason' in p:
                state.setdefault('reason', p['reason'])
        elif event == 'check_stopped':
            state['reason'] = p['reason']
        if p.get('failed_checks'):
            state['failures'] = p['failed_checks']
            if r:
                state['roles'][r] = '检查失败'
        if event == 'integration_checked':
            state.update(evaluation=row['seq'], failed=p['failed_checks'])
    return state


class Session:
    def __init__(self, log, run, plan, validate, guard=lambda: None, existing=None):
        self.log, self.id, self.plan, self.validate = log, run, plan, validate
        self.guard = guard
        self.existing = existing
        self.provider = plan['paths']['A'][0] if existing else 'intentlog/log.py'
        if existing:
            from .existing import interface
            self.interface = interface
        else:
            self.interface = signature
        self.ready = asyncio.Event()
        self.ended = False
        self.objects = {}
        self.bases = {}
        self.deliveries = {}
        self.acks = set()
        self.repair = None
        self.repair_kind = 'combination_only'
        self.initial_deps = {}
        self.signals = {r: asyncio.Event() for r in [*plan['roles'], 'B2']}
        self.pubs = {
            r: BundlePublisher(log, run, r, plan['paths'][r], plan['suite_hash'], self.check_bundle)
            for r in plan['roles']
            if r != 'A'
        }

    def event(self, kind, **fields):
        require(not self.ended, 'closed')
        return self.log.append(self.id, kind, fields)['seq']

    def freeze(self, role, commit):
        files = read_files(self.plan['roles'][role]['path'], commit, self.plan['paths'][role])
        refs = {}
        for name, text in files.items():
            ref = sha(text.encode())
            self.objects[ref] = text
            refs[name] = ref
        return refs

    def remember(self, refs):
        ref = digest(refs)
        self.objects[ref] = refs
        return ref

    def texts(self, refs):
        return {name: self.objects[key] for name, key in refs.items()}

    def fingerprint(self, owner, source):
        return self.objects[source][self.provider] if owner == 'B' else digest('independent')

    async def check_bundle(self, refs, source, suite_hash):
        require(suite_hash == self.plan['suite_hash'], 'wrong_suite')
        owner = 'B' if set(refs) == set(self.plan['paths']['B']) else 'C'
        inputs = self.texts(refs)
        if owner == 'B':
            inputs.update(self.texts(self.objects[source]))
        failed = await self.validate(owner, inputs)
        if self.existing and failed and owner == 'B' and not self.repair and self.pubs['B'].current():
            # This published candidate already passed on its original basis.
            await self.prove_failure(inputs, failed, [])
        return failed

    async def verify_rejection(self, owner, receipt, original):
        data = receipt['payload']
        require(owner == 'B' and not self.repair and data['files'] == self.deliveries['B']['refs']
                and data['command_id'] == self.deliveries['B']['basis'], 'wrong_candidate')
        inputs = self.texts(data['files'])
        inputs.update(self.texts(self.deliveries['A']['refs']))
        return await self.prove_failure(inputs, data['failed_checks'], original)

    async def prove_failure(self, inputs, failed, original):
        try:
            issued = self.bases[self.deliveries['B']['basis']]['result']
            kind = await self.existing.prove(inputs, failed, original)
            own = kind == 'own_defect'
            require(own or (kind == 'combination_only' and
                    issued['dependency_seq'] == self.initial_deps['B']), 'not_late')
            self.guard()
            for role in ('A', 'B'):
                verify(self.plan, role, self.deliveries[role]['commit'])
            self.event('defect_verified' if own else 'combination_verified', owner='B',
                       matrix='1010' if own else '1110', tests=failed,
                       candidate=self.deliveries['B']['commit'], source=self.deliveries['A']['commit'],
                       suite=self.plan['suite_hash'])
            self.repair_kind = kind
            return kind
        except Rejected as error:
            self.event('check_stopped', owner='B', reason=str(error), failed_checks=failed)
            raise

    def issue(self, role):
        repairing = role == 'B' and self.repair is not None
        attempt = 'B2' if repairing else role
        dep = self.pubs[role].dependency_version() if role == 'B' else None
        snapshot = dep['payload']['snapshot'] if dep else None
        dep_seq = dep['seq'] if dep else self.initial_deps.get(role, 0)
        basis = digest([self.id, attempt, dep_seq])
        if basis in self.bases:
            return self.bases[basis]['result']
        result = dict(
            status='repair' if repairing else 'ready',
            owner=role,
            attempt=attempt,
            paths=self.plan['paths'][role],
            baseline=self.plan['base'],
            initial=self.plan['roles'][role]['initial'],
            dependency_seq=dep_seq,
            basis=basis,
        )
        if dep:
            api = self.interface(self.objects[self.objects[snapshot][self.provider]])
            require(api, 'unsupported_signature')
            result.update(interface=api, dependency=snapshot)
        base = 0
        if repairing:
            base = self.repair['base']
            if self.existing:
                result['reason'] = self.repair_kind
            result.update(
                commit=self.deliveries['B']['commit'], failed_checks=self.repair['failed'], remaining=0
            )
            self.event('repair_claimed', owner=role, cause=self.repair['cause'])
        seq = self.event(
            'materials_issued',
            owner=role,
            attempt=attempt,
            base_bundle_seq=base,
            dependency_seq=dep_seq,
            basis=basis,
            input_hash=digest(result),
        )
        self.bases[basis] = dict(seq=seq, base=base, result=dict(result, based_on_seq=seq))
        return self.bases[basis]['result']

    def deliver(self, role, basis, commit):
        require(basis in self.bases, 'unknown_basis')
        info = self.bases[basis]
        issued = info['result']
        require(role == issued['owner'], 'wrong_owner')
        attempt = issued['attempt']
        if attempt in self.deliveries:
            previous = self.deliveries[attempt]
            require((basis, commit) == (previous['basis'], previous['commit']), 'conflicting_delivery')
            return previous['receipt']
        require(basis in self.acks, 'unconfirmed_material')
        require(bool(commit), 'missing_head')
        after = self.deliveries['B']['commit'] if attempt == 'B2' else None
        verify(self.plan, role, commit, after=after)
        refs = self.freeze(role, commit)
        receipt = dict(status='received', ticket=basis, attempt=attempt, commit=commit)
        self.event(
            'delivery_received',
            owner=role,
            attempt=attempt,
            basis=basis,
            commit=commit,
            files=refs,
            based_on_seq=info['seq'],
            dependency_seq=issued['dependency_seq'],
        )
        self.deliveries[attempt] = dict(receipt=receipt, basis=basis, refs=refs, commit=commit)
        self.signals[attempt].set()
        return receipt

    def valid_ticket(self, role, ticket):
        return any(
            k in self.deliveries and ticket == self.deliveries[k]['basis']
            for k in ([role, 'B2'] if role == 'B' else [role])
        )

    def request(self, role, op, **fields):
        require(not self.ended and self.ready.is_set() and role in self.plan['roles'], 'closed')
        self.guard()
        if op == 'deliver':
            return self.deliver(role, **fields)
        if op == 'ack':
            basis = fields['basis']
            require(basis in self.bases and self.bases[basis]['result']['owner'] == role, 'wrong_basis')
            if basis not in self.acks:
                self.acks.add(basis)
                self.event(
                    'tool_acknowledged',
                    owner=role,
                    basis=basis,
                    repair=self.bases[basis]['result']['attempt'] == 'B2',
                )
            return dict(status='acknowledged')
        require(op in ('sync', 'wait'), 'unknown_operation')
        if op == 'wait':
            require(self.valid_ticket(role, fields.get('ticket')), 'wrong_ticket')
        row = self.plan['roles'][role]
        if role in self.deliveries:
            if role == 'B' and self.repair and 'B2' not in self.deliveries:
                if not any(b['result']['attempt'] == 'B2' for b in self.bases.values()):
                    verify(self.plan, 'B', self.deliveries['B']['commit'])
                return self.issue(role)
            return self.outcome(role)
        head = identity(row, self.plan)
        history(row['path'], row['initial'], head, self.plan['paths'][role])
        return self.issue(role)

    def outcome(self, role):
        result = self.deliveries['B2' if role == 'B' and 'B2' in self.deliveries else role]['receipt']
        rows = self.log.read(self.id)
        if rows[-1]['type'] == 'run_finished':
            state = project(rows)
            return dict(result, status=state['status'], reason=state.get('reason'))
        if role == 'C' and self.pubs[role].current():
            return dict(result, status='passed')
        if role == 'A' and any(e['type'] == 'upstream_published' for e in rows):
            return dict(result, status='published')
        return dict(result, status='waiting')

    async def upstream(self):
        await self.signals['A'].wait()
        refs = self.deliveries['A']['refs']
        files = self.texts(refs)
        failed = await self.validate('A', files)
        self.event('source_checked', owner='A', failed_checks=failed)
        if failed or not self.interface(files[self.provider]):
            self.event('check_stopped', reason='invalid_source')
            raise Rejected('invalid_source')
        return self.remember(refs)

    async def submit(self, role):
        await self.signals[role].wait()
        data = self.deliveries[role]
        basis = self.bases[data['basis']]
        pub = self.pubs[role]
        return await pub.submit(
            data['basis'],
            basis['base'],
            basis['seq'],
            basis['result']['dependency_seq'] or pub.dependency_version()['seq'],
            data['refs'],
        )

    async def reopen(self, job, context):
        require(job.owner == 'B' and not self.repair, 'duplicate_repair')
        self.repair = dict(
            failed=list(job.failed_checks), base=context.base_bundle_seq, cause=job.recheck_seq
        )
        await self.signals['B2'].wait()
        return self.deliveries['B2']['refs']

    async def integration(self, source, bundles):
        refs = dict(self.objects[source])
        for files in bundles.values():
            refs.update(files)
        failed = await self.validate('all', self.texts(refs))
        try:
            for role in self.plan['roles']:
                delivered = self.deliveries.get('B2') if role == 'B' else None
                await asyncio.to_thread(
                    verify, self.plan, role, (delivered or self.deliveries[role])['commit']
                )
            # Recheck the participating refs together after potentially slow per-tree checks.
            from .project import git

            refs = git(
                self.plan['roles']['A']['path'],
                'for-each-ref',
                '--format=%(objectname) %(refname)',
                'refs/heads',
            )
            heads = {
                name: oid for oid, name in (line.split(' ', 1) for line in refs.decode().splitlines())
            }
            for role, row in self.plan['roles'].items():
                final = 'B2' if role == 'B' and self.repair else role
                require(
                    heads.get('refs/heads/' + row['branch']) == self.deliveries[final]['commit'],
                    'head_changed',
                )
            self.guard()
        except Rejected as error:
            self.event('check_stopped', reason=str(error))
            raise
        return failed

    async def run(self):
        require(not self.log.read(self.id), 'reuse')
        self.event(
            'run_started',
            base=self.plan['base'],
            roles=list(self.plan['roles']),
            starts={r: w['initial'] for r, w in self.plan['roles'].items()},
            suite=self.plan['suite_hash'],
            binding=digest(self.plan),
            **(dict(test_evidence=self.existing.evidence()) if self.existing else {}),
        )
        try:
            base = self.remember(self.freeze('A', self.plan['base']))
            for role, pub in self.pubs.items():
                self.initial_deps[role] = pub.dependency_published(base, self.fingerprint(role, base))
            self.ready.set()
            return await finish_after_delivery(
                self.pubs,
                self.upstream,
                self.fingerprint,
                self.reopen,
                self.integration,
                remaining_repairs={r: int(r == 'B') for r in self.pubs},
                initial_work={r: lambda r=r: self.submit(r) for r in self.pubs},
                delivery_routes={'B': self.existing.routes if self.existing else set(self.plan['routes'])},
                verify_rejection=self.verify_rejection if self.existing else None,
            )
        finally:
            self.ended = True
            self.ready.set()
            if self.log.read(self.id)[-1]['type'] != 'run_finished':
                self.log.append(self.id, 'run_finished', dict(status='interrupted', reason='startup'))
