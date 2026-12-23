"""Trusted 012 terminal supervisor. Claude gets only a disposable workdir and local grant."""

import hashlib
import json
import os
import select
import signal
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CLAUDE = '/opt/homebrew/Caskroom/claude-code/2.1.345/claude'


def hashes(folder):
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.iterdir()
        if p.is_file() and not p.is_symlink() and p.stat().st_size <= 16384
    }


def policy(work, port):
    return f'''(version 1)
(deny default)
(allow process-exec (literal "{CLAUDE}"))
(allow sysctl-read process-info* file-read-metadata)
(allow file-read* (literal "/") (literal "{CLAUDE}") (subpath "/System")
  (subpath "/usr/lib") (subpath "/usr/share/icu") (subpath "/private/var/db/timezone") (subpath "/private/var/db/dyld") (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random")
  (subpath "{work}") (literal "{work.parent}/empty/claude-{os.getuid()}"))
(allow file-write* (literal "/dev/null") (subpath "{work}") (literal "{work.parent}/empty/claude-{os.getuid()}"))
(allow network-outbound (remote ip "localhost:{port}"))
'''


def command(work, port, key):
    home = str(work.parent / 'empty')
    env = dict(
        HOME=home,
        PATH='/usr/bin:/bin',
        TMPDIR=home,
        LANG='en_US.UTF-8',
        ENABLE_TOOL_SEARCH='false',
        CLAUDE_CODE_TMPDIR=home,
        CLAUDE_CONFIG_DIR=home,
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',
        CLAUDE_CODE_DISABLE_AUTO_MEMORY='1',
        DISABLE_AUTOUPDATER='1',
        CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY='1',
        CLAUDE_CODE_DISABLE_TERMINAL_TITLE='1',
        ANTHROPIC_BASE_URL=f'http://127.0.0.1:{port}',
        ANTHROPIC_AUTH_TOKEN=key,
        ANTHROPIC_MODEL='deepseek-flash',
        ANTHROPIC_DEFAULT_HAIKU_MODEL='deepseek-flash',
    )
    args = [
        '/usr/bin/sandbox-exec',
        '-p',
        policy(work, port),
        CLAUDE,
        '-p',
        '--strict-mcp-config',
        '--restricted',
        '--tools',
        'Write',
        '--allowedTools',
        'Write',
        '--permission-mode',
        'acceptEdits',
        '--no-session-persistence',
        '--system-prompt-snapshot',
        'off',
        '--output-format',
        'json',
        '--max-turns',
        '6',
        '--model',
        'deepseek-flash',
        '--system-prompt',
        'Complete this bounded order task using Write. Return the exact receipt only.',
    ]
    return args, env


def stop_group(proc):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        for _ in range(50):
            proc.poll()
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
    raise RuntimeError('unconfirmed exit')


def execute(work, job, heartbeat, started):
    args, env = command(work, job['port'], job['key'])
    proc = subprocess.Popen(
        args,
        cwd=work,
        env=env,
        start_new_session=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            started(proc.pid)
            result = pool.submit(proc.communicate, job['task'].encode())
            deadline = time.monotonic() + 180
            while not result.done():
                if time.monotonic() > deadline or not heartbeat():
                    raise RuntimeError('lease expired')
            raw, err = result.result()
        finally:
            stop_group(proc)
            proc.wait()
    # Never echo CLI stdout, errors, thought blocks or conversation ids.
    try:
        answer = json.loads(raw)
        ok = not answer['is_error'] and answer['result'].strip() == job['receipt']
    except (ValueError, KeyError, TypeError, AttributeError):
        ok = False
    return dict(
        code=proc.returncode,
        done=job['receipt'] if ok else '',
        hashes=hashes(work),
        stderr_size=len(err),
        stdout_size=len(raw),
    )


def send(channel, **fields):
    channel.sendall((json.dumps(fields) + '\n').encode())


def main():
    root = Path(__file__).parent
    with socket.socket(socket.AF_UNIX) as lease, socket.socket(socket.AF_UNIX) as coord:
        lease.settimeout(3)
        lease.connect(str(root / 'probe.sock'))
        secret = os.environ.pop('INTENT_PROBE')
        send(
            lease,
            v=1,
            pid=os.getpid(),
            cwd=os.getcwd(),
            handle=os.environ['ORCA_TERMINAL_HANDLE'],
            token=secret,
        )
        if lease.makefile('rb').readline(32) != b'grant\n':
            return
        lease.sendall(b'ack\n')
        coord.settimeout(20)
        coord.connect(str(root / 'agent.sock'))
        send(coord, v=1, pid=os.getpid(), challenge=hashlib.sha256(secret.encode()).hexdigest())
        reader = coord.makefile('rb')
        job = json.loads(reader.readline(65536))
        work = root / 'jobs' / job['role'] / 'work'
        if list(work.iterdir()) or hashlib.sha256(job['task'].encode()).hexdigest() != job['digest']:
            return
        send(coord, received=job['digest'])
        if reader.readline(32) != b'start\n':
            return
        last = time.monotonic()

        def heartbeat():
            nonlocal last
            ready = select.select([lease, coord], [], [], 0.1)[0]
            if coord in ready:
                return False
            if lease in ready:
                data = lease.recv(512)
                if not data or any(x != b'lease' for x in data.splitlines()):
                    return False
                last = time.monotonic()
            return time.monotonic() - last < 3

        try:
            reply = execute(work, job, heartbeat, lambda pid: send(coord, started=pid))
            send(coord, **reply)
            reader.readline(32)
        except (OSError, RuntimeError):
            return


if __name__ == '__main__':
    signal.signal(signal.SIGHUP, lambda *_: (_ for _ in ()).throw(SystemExit()))
    signal.signal(signal.SIGTERM, signal.getsignal(signal.SIGHUP))
    try:
        main()
    except Exception:
        raise SystemExit(1) from None
