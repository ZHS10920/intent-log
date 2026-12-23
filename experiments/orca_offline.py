"""012 T-04b. Synthetic responses only, never used by the paid experiment."""

import json

from domains.d2_api import APIRepairDomain
from examples.api_migration import FORMATTER, consumer_files


def respond(body):
    messages = body['messages']
    data = json.loads(messages[0]['content'])
    manifest = data['assignment']
    owner = manifest['role']
    if len(messages) == 1:
        if owner == 'A':
            files = {'api_contract.json': APIRepairDomain(None, None).expected('H')}
        elif owner == 'C':
            files = {'formatting.py': FORMATTER}
        else:
            files = consumer_files(json.loads(manifest['inputs']['api_contract.json']))
        blocks = [
            dict(
                type='tool_use',
                name='Write',
                id='toolu_' + str(i),
                input=dict(file_path=k, content=v if isinstance(v, str) else json.dumps(v)),
            )
            for i, (k, v) in enumerate(files.items())
        ]
        stop = 'tool_use'
    else:
        blocks = [dict(type='text', text=data['receipt'])]
        stop = 'end_turn'
    return dict(
        id='msg_synthetic',
        type='message',
        role='assistant',
        model=body['model'],
        content=blocks,
        stop_reason=stop,
        stop_sequence=None,
        usage=dict(input_tokens=100, output_tokens=10),
    )


async def fault(scenario):
    """AC-08d. Hold all local responses, then stop this isolated session only."""
    import asyncio
    import os
    import secrets
    import signal
    import subprocess
    import threading

    from experiments.orca_live import (
        KEY,
        PLUGIN,
        Budget,
        EventLog,
        Gateway,
        Live,
        supervise,
    )
    from experiments.orca_probe_run import alive, orca, preflight, require

    root, project, host = preflight()
    require(scenario in ('cancel', 'unload', 'host'), 'unknown fault')
    require(not (root / 'jobs').exists(), 'prior jobs')
    release = threading.Event()

    def hold(body):
        release.wait(45)
        return respond(body)

    run = secrets.token_hex(8)
    log = EventLog(PLUGIN.parents[1] / 'artifacts/orca-012-live' / ('fault-' + run + '.sqlite'))
    gate = Gateway(Budget(log, run), hold)
    lab = Live(root, project, run, log, gate, 'offline')
    task = asyncio.create_task(supervise(lab, host))
    try:
        for _ in range(300):
            if task.done() or len(gate.active) == 3:
                break
            await asyncio.sleep(0.1)
        require(len(gate.active) == 3, 'not all CLI sessions active')
        if scenario == 'cancel':
            data = json.dumps(dict(op='cancel', run=run))
            await asyncio.to_thread(orca, 'plugin', 'dev', 'request', KEY, 'ordersLab', '--data', data)
        elif scenario == 'unload':
            await asyncio.to_thread(orca, 'plugin', 'dev', 'unload', str(PLUGIN))
            lab.loaded = False
        else:
            app = subprocess.check_output(['/bin/ps', '-p', str(host), '-o', 'command=']).decode()
            require(
                '/Applications/Orca.app/' in app and '--user-data-dir=' + str(root / 'profile') in app,
                'wrong instance',
            )
            os.kill(host, signal.SIGTERM)
        pids = [r['payload']['pid'] for r in log.read(run) if 'pid' in r['payload']]
        for _ in range(120):
            if not any(alive(p) for p in pids) and (scenario != 'host' or not alive(host)):
                break
            await asyncio.sleep(0.1)
        require(len(pids) == 6 and not any(alive(p) for p in pids), 'exit unconfirmed')
        require(scenario != 'host' or not alive(host), 'host exit unconfirmed')
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    rows = log.read(run)
    require(
        rows[-1]['type'] == 'run_finished'
        and rows[-1]['payload']['status'] != 'complete'
        and gate.budget.counts == dict(A=1, B=1, C=1)
        and not gate.budget.pending
        and not gate.server.is_serving()
        and not any(e['type'] == 'delivery_received' for e in rows),
        'late delivery or new request',
    )
    print('fault verified', scenario, run, '6 exited, 3 mock calls, no delivery')
    (root / 'jobs').rename(root / ('fault-' + run))
    log.close()


if __name__ == '__main__':
    import asyncio
    import os
    import sys

    os.umask(0o077)
    asyncio.run(fault(sys.argv[1]))
