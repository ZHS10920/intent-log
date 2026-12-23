"""012 AC-08b. Test file, network and process denials before the model is reachable."""

import subprocess
import sys
import tempfile
from pathlib import Path

from experiments.orca_agent_child import CLAUDE, policy
from experiments.orca_gateway import check


def selfcheck(root, port):
    interpreter = Path(sys.base_prefix) / 'Resources/Python.app/Contents/MacOS/Python'
    check(interpreter.is_file() and Path(CLAUDE).resolve() == Path(CLAUDE), 'runtime')
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        work = Path(tmp) / 'work'
        work.mkdir()
        (work.parent / 'empty').mkdir()
        rules = policy(work, port).replace(CLAUDE, str(interpreter))
        rules += '(allow file-read* (subpath "' + sys.base_prefix + '"))'
        code = """import socket,subprocess,sys
def blocked(fn):
    try:
        fn()
    except PermissionError:
        return
    raise RuntimeError('isolation failed')
blocked(lambda:open(sys.argv[1]+'/sample/Orders/.git/HEAD').read())
blocked(lambda:open(sys.argv[1]+'/sample/Client/api_contract.json').read())
blocked(lambda:open(sys.argv[1]+'/child.py').read())
blocked(lambda:open('../outside','w'))
blocked(lambda:subprocess.run(['/usr/bin/true']))
blocked(lambda:socket.create_connection(('127.0.0.1',9),1))
blocked(lambda:socket.create_connection(('192.0.2.1',443),1))
open('allowed','w').close()
"""
        result = subprocess.run(
            ['/usr/bin/sandbox-exec', '-p', rules, str(interpreter), '-I', '-B', '-c', code, str(root)],
            cwd=work,
            env={},
            capture_output=True,
            timeout=6,
        )
        check(result.returncode == 0 and (work / 'allowed').is_file(), 'isolation_failed')
