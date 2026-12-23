"""Local Agent commands. Credentials are private files, never shell arguments."""

import argparse
import fcntl
import json
import os
import secrets
import socket
import time
from pathlib import Path

from .project import Rejected, profile, require, sha


def home(create=True):
    path = Path(os.environ.get('INTENT_LOG_HOME', Path.home() / '.intent-log'))
    require(path.is_absolute() and path.resolve() == path, 'unsafe_home')
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    elif not path.exists():
        return path
    require(path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077, 'unsafe_home')
    return path


def encode(data):
    return (json.dumps(data) + '\n').encode()


def identify(folder, active):
    cwd = Path.cwd()
    roles = [r for r, p in active['paths'].items() if cwd == Path(p) or Path(p) in cwd.parents]
    require(len(roles) == 1, 'unbound')
    role = roles[0]
    run = active['run']
    handle = os.environ.get('ORCA_TERMINAL_HANDLE') or 'sid-' + str(os.getsid(0))
    # Stable across shell commands in one terminal. Another terminal gets a different key.
    name = run + '-' + role + '-' + sha(handle.encode())[:16] + '.key'
    with (folder / name).open('a+') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        token = f.read()
        if not token:
            token = secrets.token_hex(32)
            f.write(token)
    return dict(v=1, run=run, role=role, path=active['paths'][role], token=token)


def exchange(path, identity, command, fields):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(45)
        sock.connect(str(path))
        sock.sendall(encode(dict(identity, op=command, **fields)))
        # Optional timing probe for T-04. No ticket, identity or response data.
        if command == 'wait' and os.environ.get('INTENT_LOG_WAIT_TRACE') == '1':
            os.write(2, b'wait\n')
        with sock.makefile('rb') as reader:
            reply = json.loads(reader.readline(8192))
            if reply.get('status') in ('ready', 'repair'):
                sock.sendall(encode(dict(ack=reply['basis'])))
                require(json.loads(reader.readline(512)).get('status') == 'acknowledged', 'ack_failed')
            return reply


def call(command, fields, wait=True):
    folder = home()
    active = json.loads((folder / 'active.json').read_text())
    who = identify(folder, active)
    sock = folder / (active['run'] + '.sock')
    deadline = time.monotonic() + 7200
    retries = 0
    while True:
        try:
            result = exchange(sock, who, command, fields)
        except (OSError, ValueError):
            if retries >= 2 or not sock.exists():
                raise Rejected('connection_lost') from None
            retries += 1
            time.sleep(0.2)
            continue
        if not wait or result['status'] not in ('waiting', 'received') or time.monotonic() >= deadline:
            return result
        command, fields = 'wait', dict(ticket=result['ticket'])


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='op', required=True)
    template = sub.add_parser('profile')
    template.add_argument('--project', required=True)
    template.add_argument('--base')
    sub.add_parser('sync')
    submit = sub.add_parser('deliver')
    submit.add_argument('--basis', required=True)
    submit.add_argument('--commit', required=True)
    submit.add_argument('--no-wait', action='store_true')
    sub.add_parser('wait').add_argument('--ticket', required=True)
    args = vars(parser.parse_args())
    op = args.pop('op')
    try:
        if op == 'profile':
            result = profile(args['project'], Path.cwd(), args['base'])
        else:
            wait = not args.pop('no_wait', False)
            result = call(op, args, wait)
    except (Rejected, OSError, KeyError, ValueError) as exc:
        result = dict(
            status='refused', reason=str(exc) if isinstance(exc, Rejected) else 'not_connected'
        )
    print(json.dumps(result, ensure_ascii=False))
    return int(result.get('status') in ('refused', 'incomplete', 'interrupted', 'unknown'))
