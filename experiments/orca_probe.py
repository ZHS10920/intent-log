"""012 T-04a. Disposable macOS probe, with no real agent binary or model."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile

from examples.orca_delivery import prepare
from examples.orca_orders import git


def validate(state, attempt, path):
    return (state.get('attempt') == attempt and state.get('cwd') == path
            and state.get('status') == 'matched' and state.get('ack') is True
            and bool(state.get('workspace')) and bool(state.get('hook'))
            and state['hook'] == state.get('host') == state.get('process')
            and type(state.get('pid')) is int and state['pid'] > 1)


def isolated_sample():
    if shutil.which('aider'):
        raise RuntimeError('aider must not be installed')
    os.umask(0o077)
    root = Path(tempfile.mkdtemp(prefix='intent-d05-',dir='/private/tmp'))
    for folder in ['home','profile','bin']:
        (root/folder).mkdir()
    prepare(root/'sample')
    git(root/'sample/Orders','worktree','add','-qb','control',str(root/'sample/Control'))
    # Verify a missed hook in the actual terminal before loading the plugin.
    stub = root/'bin/aider'
    stub.write_text('#!/bin/sh\nprintf "inert\\n" >> '+str(root/'fallback')+'\nexit 0\n')
    stub.chmod(0o700)
    for rc in ('.zshenv','.zprofile','.zshrc','.bash_profile','.bashrc'):
        (root/'home'/rc).write_text('export PATH='+str(root/'bin')+':/usr/bin:/bin:/usr/sbin:/sbin\n')
    shutil.copyfile(Path(__file__).with_name('orca_probe_child.py'),root/'child.py')
    (root/'probe.sb').write_text(f'''(version 1)
(deny default)
(allow process-exec sysctl-read process-info* file-read-metadata)
(allow file-read* (literal "/") (subpath "/System") (subpath "/usr") (subpath "/Library/Developer")
  (subpath "/private/var/db/dyld") (literal "/dev/null") (literal "/dev/urandom")
  (subpath "{root}/sample") (literal "{root}/child.py") (literal "{root}/probe.sock"))
(allow file-write* (literal "/dev/null"))
(allow network-outbound (remote unix-socket (literal "{root}/probe.sock")))
''')
    return root


def selfcheck(root):
    # Check the exact Python invocation under the OS policy before registration.
    cmd=['/usr/bin/sandbox-exec','-f',str(root/'probe.sb'),'/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/Resources/Python.app/Contents/MacOS/Python','-I','-B']
    env=dict(PATH='/usr/bin:/bin',LANG='en_US.UTF-8',INTENT_PROBE='selfcheck',
             ORCA_TERMINAL_HANDLE='term_test')
    cwd=root/'sample/Orders'
    blocked="""import socket
try:
    socket.socket().connect(('127.0.0.1',9))
except PermissionError:
    pass
else:
    raise RuntimeError('unexpected IP access')
"""
    subprocess.run(cmd+['-c',blocked],env=env,cwd=cwd,check=True,timeout=5)
    path=root/'probe.sock'
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        server.listen(1)
        server.settimeout(5)
        with subprocess.Popen(cmd+[str(root/'child.py')],env=env,cwd=cwd) as child:
            try:
                with server.accept()[0] as control:
                    control.settimeout(2)
                    hello=json.loads(control.recv(2048))
                    if hello!=dict(v=1,pid=child.pid,handle='term_test',cwd=str(cwd),token='selfcheck'):
                        raise RuntimeError('wrong isolation handshake')
                    control.sendall(b'grant\n')
                    if control.recv(32)!=b'ack\n':
                        raise RuntimeError('missing ack')
                if child.wait(timeout=4):
                    raise RuntimeError('failed shutdown')
            finally:
                if child.poll() is None:
                    child.kill()
                path.unlink()


if __name__=='__main__':
    sample=isolated_sample()
    print(sample,flush=True)
    selfcheck(sample)
