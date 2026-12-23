"""012. Real Git delivery with local scripts or a supervised experiment executor."""
import asyncio
import hashlib
import json

from domains.d2_api import APIRepairDomain
from examples.api_migration import FORMATTER, consumer_files
from examples.orca_compare import CHECKS, OWNERS, SUITE, evaluate, read_blob, unique
from examples.orca_delivery import CONTRACT, DeliveryError, assign, commit, repair_tree
from experiments.local_repair_sandbox import Sandbox
from intentlog.bundle_publication import BundlePublisher
from intentlog.late_delivery import finish_after_delivery
from intentlog.local_repair import digest

MODES = ('late', 'early', 'compatible', 'invalid')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


async def _coordinate(root, log, run, mode, budget, *, interval=2, workspace_ids=None, executor=None):
    if mode not in (MODES if executor is None else ("natural","delayed")) or type(budget) is not int or budget not in (0, 1):
        raise ValueError('invalid settings')
    if log.read(run):
        raise ValueError('run already exists')
    domain = APIRepairDomain(None, None)
    sandbox = Sandbox()
    objects = {}

    def store(raw):
        ref = sha(raw)
        objects[ref] = raw
        return ref

    def contract(ref):
        return json.loads(objects[ref], object_pairs_hook=unique)

    def fingerprint(owner, ref):
        api = contract(ref)
        if owner == 'C':
            return digest(api['response_schema'])
        return digest({k:api[k] for k in ('method','path','query_parameter','status_map')})

    async def checks(refs, ref, suite):
        if suite != SUITE:
            raise DeliveryError('wrong_suite')
        files = {name:objects[key].decode() for name,key in refs.items()}
        files[CONTRACT] = objects[ref].decode()
        failed = await asyncio.to_thread(evaluate, sandbox, contract(ref), files)
        allowed = {key for name in refs for key in CHECKS[name]}
        return [key for key in failed if key in allowed]

    log.append(run, 'run_started', dict(mode=mode, budget=budget, suite=SUITE,
                                       workspaces=workspace_ids or [], executor='script' if executor is None else 'claude-code'))
    await asyncio.to_thread(sandbox.selfcheck)
    tasks = assign(root, run)
    initial = store(read_blob(tasks['A'].path, tasks['A'].base, CONTRACT))
    if contract(initial) != domain.initial():
        raise DeliveryError('invalid_seed')
    pubs = {o:BundlePublisher(log,run,o,tasks[o].allowed,SUITE,checks) for o in 'BC'}
    deps = {o:p.dependency_published(initial, fingerprint(o, initial)) for o,p in pubs.items()}
    first_b, changed, c_done = asyncio.Event(), asyncio.Event(), asyncio.Event()
    repair_active = asyncio.Event()

    def register(task, dep, command, **extra):
        return log.append(run,'attempt_assigned',dict(owner=task.owner, attempt=task.name,
            branch=task.name, workspace=task.path.name, base=task.base, command_id=command,
            paths=task.allowed, dependency=dep, **extra))

    initial_tasks = {o:register(t, initial, t.name, dependency_seq=deps.get(o))
                     for o,t in tasks.items()}

    async def script(task, assignment):
        """Timing controls belong only to the fixture. No script writes the event log."""
        job = assignment['payload']
        material = {**job.get('files',{}), CONTRACT:job['dependency']}
        inputs = {name:read_blob(task.path,task.base,name) for name in material}
        if {name:sha(raw) for name,raw in inputs.items()} != material:
            raise DeliveryError('wrong_material')
        received(task, assignment, material)
        api = json.loads(inputs[CONTRACT])
        if task.owner == 'A':
            if mode == 'late':
                await first_b.wait()
            target = domain.expected('H')
            if mode == 'invalid':
                target['query_parameter'] = 'unexpected'
            data = {CONTRACT:json.dumps(target)}
        elif task.owner == 'C':
            commit(task.path, {'formatting.py':'# Draft'}, 'WIP')
            # Scripted interleaving: finish C during B repair. The coordinator
            # has no C dependency on B, and the script can also finish alone.
            if mode in ('late', 'early') and budget:
                try:
                    await asyncio.wait_for(repair_active.wait(), 20)
                except asyncio.TimeoutError:
                    pass
            data = {'formatting.py':FORMATTER}
        else:
            if 'failed_checks' in job:
                repair_active.set()
                await c_done.wait()
            elif mode in ('early','compatible'):
                await changed.wait()
            if mode == 'compatible':
                # Explicit control: the script takes the published update before submission.
                raw = read_blob(tasks['A'].path, tasks['A'].delivered, CONTRACT)
                api = json.loads(raw)
                received_update(task, sha(raw))
            data = {name:text if isinstance(text,str) else json.dumps(text)
                    for name,text in consumer_files(api).items()}
        commit(task.path, data, task.marker)

    def received(task, assignment, material):
        log.append(run, 'materials_received', dict(owner=task.owner, attempt=task.name,
                   assignment_seq=assignment['seq'], files=material))

    def received_update(task, ref):
        version = pubs[task.owner].dependency_version()
        if version['payload']['snapshot'] != ref:
            raise DeliveryError('wrong_material')
        log.append(run, 'script_update_received', dict(attempt=task.name,
                   dependency_seq=version['seq'], dependency=ref))

    async def collect(task, assignment):
        if executor is not None:
            from examples.orca_orders import git
            frozen = await executor(task, assignment)
            if (task.head() != task.base or set(frozen) != set(task.allowed)
                    or git(task.path, 'status', '--porcelain', '--ignored')):
                raise DeliveryError('changed_workspace')
            commit(task.path, frozen, task.marker)
            delivery = task.collect()
            if not delivery or delivery[1] != frozen:
                raise DeliveryError('changed_candidate')
            head, files = delivery
            refs = {name:store(raw) for name,raw in files.items()}
            log.append(run,'delivery_received',dict(owner=task.owner,attempt=task.name,
                       assignment_seq=assignment['seq'],commit=head,files=refs,committer='adapter'))
            return refs
        worker = asyncio.create_task(script(task,assignment))
        log.append(run,'script_started',dict(assignment_seq=assignment['seq'],attempt=task.name))
        try:
            while True:
                await asyncio.sleep(interval)
                if worker.done():
                    worker.result()
                delivery = task.collect()
                if delivery:
                    head, files = delivery
                    refs = {name:store(raw) for name,raw in files.items()}
                    log.append(run,'delivery_received',dict(owner=task.owner,attempt=task.name,
                               assignment_seq=assignment['seq'],commit=head,files=refs))
                    return refs
        finally:
            worker.cancel()
            await asyncio.gather(worker,return_exceptions=True)

    async def upstream():
        files = await collect(tasks['A'], initial_tasks['A'])
        ref = files[CONTRACT]
        if contract(ref) != domain.expected('H'):
            log.append(run, 'migration_rejected', dict(snapshot=ref, reason='invalid_migration'))
            raise DeliveryError('invalid_migration')
        if mode == 'delayed':
            log.append(run,'release_held',dict(snapshot=ref))
            await first_b.wait()
            if not pubs['B'].current():
                raise DeliveryError('unpublished_client')
            log.append(run,'release_resumed',dict(snapshot=ref))
        changed.set()
        return ref

    async def submit(owner):
        task = tasks[owner]
        refs = await collect(task, initial_tasks[owner])
        basis, dep = initial_tasks[owner]['seq'], deps[owner]
        if owner == 'B' and mode == 'compatible':
            update = next(e for e in log.read(run) if e['type'] == 'script_update_received')
            basis, dep = update['seq'], update['payload']['dependency_seq']
        result = await pubs[owner].submit(task.name, 0, basis, dep, refs)
        (first_b if owner == 'B' else c_done).set()
        return result

    async def repair(job, context):
        task = repair_tree(root,tasks,{k:objects[v] for k,v in context.files.items()})
        tasks['repair'] = task
        assignment = register(task, context.dependency.snapshot, 'late-repair-'+str(context.based_on_seq),
                              files=dict(context.files), failed_checks=list(job.failed_checks),
                              dependency_seq=context.dependency.seq, remaining=job.remaining_repairs - (1 if executor is not None else 0),
                              base_bundle_seq=context.base_bundle_seq, cause_seq=job.recheck_seq)
        return await collect(task, assignment)

    async def integration(ref, bundles):
        combined = {name:key for files in bundles.values() for name,key in files.items()}
        result = await checks(combined,ref,SUITE)
        for task in tasks.values():
            if not task.delivered or task.head() != task.delivered:
                raise DeliveryError('superseded_delivery')
        if executor is not None:
            await executor.audit()
        return result

    return await finish_after_delivery(pubs, upstream, fingerprint, repair, integration,
        initial_work={o:lambda o=o:submit(o) for o in pubs}, remaining_repairs={'B':budget,'C':0},
        delivery_routes={'B':{k for name,ids in CHECKS.items() if OWNERS[name]=='B' for k in ids}})


async def coordinate(root, log, run, mode, budget, **options):
    try:
        return await _coordinate(root, log, run, mode, budget, **options)
    except DeliveryError:
        rows = log.read(run)
        if rows and rows[-1]['type'] == 'run_finished':
            return rows[-1]
        raise
