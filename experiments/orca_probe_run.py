"""Spec 012 T-04a: supervise one prepared, offline Orca development round."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time

from examples.orca_orders import git
from experiments.orca_probe import validate
from intentlog.log import EventLog

PLUGIN = Path(__file__).resolve().parents[1]/'plugins/orca-probe'
KEY = 'local.intent-log-probe'
FOLDERS = dict(A='Orders', B='Client', C='Format', B2='Repair')


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def orca(*args):
    result = subprocess.run(['orca', *args, '--environment', 'local', '--json'],
                            capture_output=True, timeout=35)
    reply = json.loads(result.stdout)
    require(result.returncode == 0 and reply.get('ok'),
            'Orca '+args[0]+' failed: '+str(reply.get('error',{}).get('code')))
    return reply['result']


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def terminal_audit(rows, paths, handles):
    """An exited PTY may leave an inert tab with a new handle."""
    remaining = []
    inactive = 0
    for row in rows:
        if row['handle'] in handles:
            remaining.append(row['handle'])
        elif row['worktreePath'] in paths:
            if row['connected'] is False and row['writable'] is False and row['ptyId'] is None:
                inactive += 1
            else:
                remaining.append(row['handle'])
    return dict(remaining=sorted(remaining), inactive=inactive)


def wait_until(check, reason, timeout=10):
    end = time.monotonic()+timeout
    while not check():
        require(time.monotonic()<end, reason)
        time.sleep(.2)


def preflight():
    home = Path(os.environ['HOME'])
    root = home.parent
    require(re.fullmatch('/private/tmp/intent-d05-[a-z0-9_]{8}',str(root)) and
            root.resolve()==root and home==root/'home' and
            os.environ['ORCA_USER_DATA_PATH']==str(root/'profile'), 'wrong profile')
    require((root/'fallback').read_text().startswith('inert\n'), 'missed-hook control required')
    require((root/'child.py').read_bytes()==Path(__file__).with_name('orca_probe_child.py').read_bytes(),
            'unexpected placeholder')
    repos = {r['path']:r['id'] for r in orca('repo','list')['repos']}
    orders = str(root/'sample/Orders')
    require(set(repos)=={str(home),orders}, 'unexpected workspace inventory')
    require(all(p['execution']=='data' for p in orca('plugin','list')['plugins']),
            'unexpected active plugin')
    return root, repos[orders], orca('status')['app']['pid']


def run(scenario):
    root, project, host_pid = preflight()
    with (root/'supervisor.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        supervise(root, project, host_pid, scenario)


def supervise(root, project, host_pid, scenario):
    sample = root/'sample'
    run_id = secrets.token_hex(8)
    attempts = list(FOLDERS) if scenario=='group' else ['A']
    config = dict(run=run_id,scenario=scenario,project=project,attempts=attempts,
                  expires=int(time.time()*1000)+180000)
    (root/'round.json').write_text(json.dumps(config))
    archive = PLUGIN.parents[1]/'artifacts/orca-012-probe'/run_id
    archive.mkdir(parents=True)
    log = EventLog(archive/'events.sqlite')
    marker = (root/'fallback').read_bytes()
    records = {}
    loaded = False

    def record(kind,**fields):
        log.append(run_id,kind,fields)
        print(kind,fields,flush=True)

    def request(op, attempt):
        data = json.dumps(dict(run=run_id,op=op,attempt=attempt))
        return orca('plugin','dev','request',KEY,'probe','--data',data)['result']

    def start(attempt):
        path = sample/FOLDERS[attempt]
        record('launch_requested',attempt=attempt,path=str(path),base=git(path,'rev-parse','HEAD').decode().strip())
        state = request('launch',attempt)
        end = time.monotonic()+20
        while state['status']=='waiting' or (state['status']=='matched' and not state['ack']
                                             and scenario!='lost'):
            require(time.monotonic()<end,'no association')
            time.sleep(.2)
            state=request('status',attempt)
        record('observed',**state)
        require(state.get('hookWorkspace') in (project+'::'+str(path),state.get('workspace')),
                'hook workspace mismatch')
        require(state.get('pid',0)>1 and alive(state['pid']), 'missing live process')
        records[attempt]=state
        if scenario=='lost':
            require(not state['ack'] and state['hook']==state['host']==state['process'] and
                    state['cwd']==str(path), 'expected missing ack')
        else:
            require(validate(state,attempt,str(path)), 'invalid association')
        require(len({s['pid'] for s in records.values()})==len(records) and
                len({s['host'] for s in records.values()})==len(records) and
                len({s['workspace'] for s in records.values()})==len(records), 'reused identity')

    def unload():
        nonlocal loaded
        orca('plugin','dev','unload',str(PLUGIN))
        loaded=False

    def retired(attempt):
        state=records[attempt]
        wait_until(lambda:not alive(state['pid']),'process still alive')
        record('exit_verified',attempt=attempt,pid=state['pid'])

    try:
        record('run_started',host_pid=host_pid,**config)
        orca('plugin','dev','load',str(PLUGIN))
        loaded=True
        require(request('ready','A')=={'run':run_id}, 'different worker')
        for attempt in attempts:
            if attempt=='B2':
                path=sample/'Repair'
                require(not path.exists(),'expected a new repair worktree')
                git(sample/'Orders','worktree','add','-qb','probe-repair',str(path))
                wait_until(lambda: any(w.get('path')==str(path) for w in
                           orca('worktree','list','--repo','name:Orders')['worktrees']),
                           'repair worktree not discovered',30)
            start(attempt)
        if scenario=='group':
            require(all(alive(s['pid']) for s in records.values()),'missing concurrent processes')
            require(request('launch','A')==records['A'],'duplicate launch')
            record('concurrent',processes=4,duplicate_launch_reused=True)
        if scenario in ('disconnect','expire'):
            request(scenario,'A')
        if scenario=='unload':
            unload()
        if scenario=='host':
            print('Await isolated host exit',flush=True)
            wait_until(lambda:not alive(host_pid),'host stop unconfirmed',45)
            loaded=False
            record('host_exit_verified',pid=host_pid)

        for attempt in attempts:
            if scenario in ('lost','disconnect','expire'):
                retired(attempt)
                observed=request('status',attempt)
                expected='ack_timeout' if scenario=='lost' else 'disconnected'
                require(observed['status']==expected,'fault did not stop the attempt')
                record('fault_observed',attempt=attempt,reason=expected)
            if loaded:
                closed=request('finish' if scenario=='group' else 'cancel',attempt)
                require(closed.get('closed') is True,'terminal close unconfirmed')
            if scenario not in ('lost','disconnect','expire'):
                retired(attempt)
        if loaded:
            unload()
        if scenario!='host':
            terminals=orca('terminal','list')
            require(not terminals['truncated'],'incomplete terminal view')
            audit=terminal_audit(terminals['terminals'], {s['cwd'] for s in records.values()},
                                 {s['host'] for s in records.values()})
            record('terminal_audit',**audit)
            require(not audit['remaining'],'terminal still present')
        require((root/'fallback').read_bytes()==marker,'unhooked launch')
        record('run_finished',status='probe_passed',models=0)
    except BaseException:
        record('run_finished',status='unknown')
        if loaded and alive(host_pid):
            unload()
        raise
    finally:
        log.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scenario',choices=['group','cancel','disconnect','expire','lost','unload','host'])
    os.umask(0o077)
    run(parser.parse_args().scenario)
