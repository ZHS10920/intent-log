"""Run the existing D2 order migration through the post-delivery coordinator."""
import asyncio
import json
from pathlib import Path
import tempfile

from domains.d2_api import APIRepairDomain, CHECK_IDS
from experiments.local_repair_sandbox import Sandbox, SandboxUnavailable
from intentlog.bundle_publication import BundlePublisher
from intentlog.late_delivery import finish_after_delivery
from intentlog.local_repair import ArtifactStore, digest
from intentlog.log import EventLog


FORMATTER = '''def format_orders(records):
    return "\\n".join(f"{r['id']}: {r['amount_cents'] / 100:.2f}" for r in records)
'''


def consumer_files(contract):
    method, path = contract['method'], contract['path']
    key, values = contract['query_parameter'], contract['status_map']
    client = f'''def build_query(status):
    values = {values!r}
    if status not in values:
        raise ValueError(status)
    return {{"method": {method!r}, "path": {path!r}, "query": {{{key!r}: values[status]}}}}
'''
    examples = [dict(input_status=status, request=dict(method=method, path=path, query={key: value}))
                for status, value in values.items()]
    return {'client.py': client, 'examples.json': examples}


async def migrate(folder, domain):
    plan = domain.plan
    store = ArtifactStore(folder/'objects', plan['owners'])
    entries = {}

    def save(name, content):
        owner = plan['owners'][name]
        entry = store.put((name, digest(content)), owner, name, content)
        entries[name, entry['hash']] = entry
        return entry['hash']

    def read(name, ref):
        return store.get(entries[name, ref])

    producer = plan['producer']
    old = save(producer, domain.initial())
    initial = {**consumer_files(read(producer, old)), 'formatting.py': FORMATTER}
    owners = {}
    for name in initial:
        owners.setdefault(plan['owners'][name], []).append(name)

    def fingerprint(owner, snapshot):
        # Internal client/example consistency is also checked on bundle submission.
        files = {**initial, producer: read(producer, snapshot)}
        return digest({name: domain.fingerprint(name, files) for name in owners[owner]})

    async def validate(refs, snapshot, suite_hash):
        contract = read(producer, snapshot)
        files = {name: read(name, ref) for name, ref in refs.items()}
        failed = []
        for name, content in files.items():
            results = await domain.validate_artifact(name, content, {'contract':contract}, files)
            failed.extend(k for k, passed in results.items() if not passed)
        return failed

    async def publish_contract():
        updated = domain.expected('H')
        result = await domain.validate_artifact(producer, updated, {'scenario':'H'}, {})
        if not all(result.values()):
            raise ValueError('invalid migration contract')
        return save(producer, updated)

    async def repair(job, context):
        generated = consumer_files(read(producer, context.dependency.snapshot))
        refs = dict(context.files)
        for name in job.allowed_paths:
            if set(job.failed_checks).intersection(CHECK_IDS[name]):
                refs[name] = save(name, generated[name])
        return refs

    async def evaluate(snapshot, bundles):
        contents = {name: read(name, ref) for refs in bundles.values() for name, ref in refs.items()}
        contents[producer] = read(producer, snapshot)
        checks = await domain.evaluate(contents, 'H')
        (folder/'final-checks.json').write_text(json.dumps(checks, indent=2)+'\n')
        return [k for group in checks.values() for k, passed in group.items() if not passed]

    log = EventLog(folder/'events.sqlite')
    try:
        publishers = {}
        for owner, names in owners.items():
            files = {name:save(name, initial[name]) for name in names}
            suite_hash = digest({name:CHECK_IDS[name] for name in names})
            p = BundlePublisher(log, folder.name, owner, names, suite_hash, validate)
            publishers[owner] = p
            dep = p.dependency_published(old, fingerprint(owner, old))
            receipt = await p.submit('initial', 0, dep, dep, files)
            if receipt['type'] != 'bundle_published':
                raise RuntimeError(f'initial delivery failed for {owner}')
        await finish_after_delivery(publishers, publish_contract, fingerprint, repair, evaluate,
                                    remaining_repairs=dict.fromkeys(owners, 1))
        events = log.read(folder.name)
        finished = events[-1]['payload']
        return {'evidence':str(folder), 'status':finished['status'],
                'repairs':[e['payload']['owner'] for e in events if e['type']=='repair_started'],
                'final_bundle_seqs':finished['bundle_seqs']}
    finally:
        log.close()


def main():
    sandbox = Sandbox()
    try:
        isolation = sandbox.selfcheck()
    except SandboxUnavailable as exc:
        raise SystemExit(str(exc)) from None
    root = Path('artifacts/api-migration-example').resolve()
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=root, prefix='run-'))
    (folder/'sandbox.json').write_text(json.dumps(isolation, indent=2)+'\n')
    report = asyncio.run(migrate(folder, APIRepairDomain(None, sandbox)))
    print(json.dumps(report))
    if report['status'] != 'complete':
        raise SystemExit(1)


if __name__ == '__main__':
    main()
