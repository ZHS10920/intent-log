"""Spec 013. A bounded read-only source tree. Keep the frozen 006 runner unchanged."""

import json
import os
import selectors
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from experiments.local_repair_sandbox import Sandbox, SandboxUnavailable


class TreeSandbox(Sandbox):
    """Use 006's selfcheck against this runner, including its scratch-only write test."""

    def __init__(self, names, cancel):
        super().__init__(timeout_s=120)
        self.names = frozenset(names)
        self.cancel = cancel

    def run(self, program, files):
        if files and (not self.verified or files.keys() != self.names):
            raise SandboxUnavailable('unexpected tree')
        python = Path(sys.base_prefix) / 'Resources/Python.app/Contents/MacOS/Python'
        if not python.is_file():
            raise SandboxUnavailable('macOS framework Python required')
        with tempfile.TemporaryDirectory(prefix='intentlog013-') as tmp:
            work = Path(tmp).resolve()
            scratch = work / 'scratch'
            scratch.mkdir()
            for name, data in files.items():
                if Path(name).is_absolute() or '..' in Path(name).parts or len(data.encode()) > 131072:
                    raise SandboxUnavailable('invalid source')
                (work / name).parent.mkdir(parents=True, exist_ok=True)
                (work / name).write_text(data)
            (work / 'runner.py').write_text(program)
            quoted = json.dumps
            profile = f"""(version 1)
(deny default)
(allow process-exec (literal {quoted(str(python))}))
(allow sysctl-read process-info* file-read-metadata)
(allow file-read* (literal "/") (subpath {quoted(str(work))}) (subpath {quoted(sys.base_prefix)})
   (subpath "/System/Library") (subpath "/usr/lib") (subpath "/private/var/db/dyld")
   (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom"))
(allow file-write* (literal "/dev/null") (subpath {quoted(str(scratch))}))"""
            command = [self.executable, '-p', profile, str(python), '-IB', str(work / 'runner.py')]
            with (
                subprocess.Popen(
                    command,
                    cwd=work,
                    env=dict(LANG='C', TMPDIR=str(scratch)),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                ) as process,
                selectors.DefaultSelector() as selector,
            ):
                selector.register(process.stdout, selectors.EVENT_READ)
                output = bytearray()
                deadline = time.monotonic() + self.timeout_s
                try:
                    while selector.get_map() or process.poll() is None:
                        if self.cancel.is_set() or time.monotonic() >= deadline:
                            raise SandboxUnavailable('cancelled_or_timeout')
                        if not selector.get_map():
                            time.sleep(0.05)
                        elif selector.select(0.05):
                            chunk = os.read(process.stdout.fileno(), 8192)
                            if not chunk:
                                selector.unregister(process.stdout)
                            output.extend(chunk)
                            if len(output) > self.output_limit:
                                raise SandboxUnavailable('output_limit')
                finally:
                    # Sandbox denies fork and unrelated executables. Only reap our own child.
                    if process.poll() is None:
                        process.kill()
                    process.wait()
                return dict(
                    stdout=output.decode(errors='replace'), returncode=process.returncode, reason=None
                )
