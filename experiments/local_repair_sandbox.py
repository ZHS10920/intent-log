"""006 AC-09/10: fixed, bounded OS-sandbox execution; never a host fallback."""

import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import tempfile
import time


class SandboxUnavailable(RuntimeError):
    pass


class Sandbox:
    def __init__(self, executable="/usr/bin/sandbox-exec", timeout_s=10, output_limit=65536):
        self.executable = executable
        self.timeout_s = timeout_s
        self.output_limit = output_limit
        self.verified = False

    def run(self, program, files):
        for name, content in files.items():
            if name not in ("client.py", "formatting.py", "examples.json", "api_contract.json"):
                raise ValueError("artifact path forbidden")
            if not isinstance(content, str) or len(content.encode("utf-8")) > 16384:
                raise ValueError("artifact size forbidden")
        if not Path(self.executable).is_file():
            raise SandboxUnavailable("sandbox executable unavailable")
        with tempfile.TemporaryDirectory(prefix="intentlog006-") as folder:
            work = Path(folder).resolve()
            scratch = work / "scratch"
            scratch.mkdir()
            for name, content in files.items():
                (work / name).write_text(content)
            (work / "runner.py").write_text(program)
            interpreter = str(Path(sys.executable).resolve())
            framework_python = Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python"
            if framework_python.is_file():
                interpreter = str(framework_python.resolve())
            reads = [str(work), str(Path(sys.base_prefix).resolve()),
                     "/System/Library", "/usr/lib", "/private/var/db/dyld"]
            profile = "(version 1)(deny default)"
            profile += "(allow process-exec (literal {}))".format(json.dumps(interpreter))
            profile += '(allow process-info*)(allow sysctl-read)(allow file-read-metadata)(allow file-read* (literal "/"))'
            profile += "(allow file-read* {})".format(" ".join(
                "(subpath {})".format(json.dumps(p)) for p in reads))
            profile += '(allow file-read* (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random"))'
            profile += '(allow file-write* (literal "/dev/null") (subpath {}))'.format(json.dumps(str(scratch)))
            command = [self.executable, "-p", profile, interpreter, "-I", "-B", str(work / "runner.py")]
            started = time.monotonic()
            try:
                proc = subprocess.Popen(command, cwd=str(work), env={"LANG": "C", "TMPDIR": str(scratch)},
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            except OSError:
                raise SandboxUnavailable("sandbox process unavailable") from None
            selector = selectors.DefaultSelector()
            output = bytearray()
            total = 0
            reason = None
            for stream in (proc.stdout, proc.stderr):
                selector.register(stream, selectors.EVENT_READ)
            try:
                while selector.get_map():
                    if time.monotonic() - started >= self.timeout_s:
                        reason = "timeout"
                        break
                    for key, _ in selector.select(min(0.05, self.timeout_s)):
                        chunk = os.read(key.fileobj.fileno(), 8192)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        total += len(chunk)
                        if total > self.output_limit:
                            reason = "output_limit"
                            break
                        if key.fileobj is proc.stdout:
                            output.extend(chunk)
                    if reason:
                        break
            finally:
                if not reason:
                    try:
                        proc.wait(timeout=max(.01, self.timeout_s-(time.monotonic()-started)))
                    except subprocess.TimeoutExpired:
                        reason = 'timeout'
                if reason:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                proc.wait()
                selector.close()
                proc.stdout.close()
                proc.stderr.close()
            return {"returncode": proc.returncode, "reason": reason,
                    "stdout": bytes(output).decode("utf-8", errors="replace"),
                    "elapsed_s": time.monotonic() - started}

    def selfcheck(self):
        self.verified = False
        with tempfile.TemporaryDirectory(prefix="intentlog006-secret-") as folder:
            secret = Path(folder).resolve() / "secret"
            secret.write_text("synthetic-probe-not-a-credential")
            outside = Path(folder).resolve() / "outside"
            program = """import json, os, socket, subprocess
checks = {}
try:
    open(%r).read()
    checks['read_denied'] = False
except PermissionError:
    checks['read_denied'] = True
try:
    open(%r, 'w').write('forbidden')
    checks['write_denied'] = False
except PermissionError:
    checks['write_denied'] = True
try:
    with socket.socket() as sock:
        sock.settimeout(0.2)
        sock.connect(('127.0.0.1', 9))
    checks['network_denied'] = False
except PermissionError:
    checks['network_denied'] = True
except OSError:
    checks['network_denied'] = False
try:
    subprocess.run(['/usr/bin/true'], check=True)
    checks['exec_denied'] = False
except PermissionError:
    checks['exec_denied'] = True
open('scratch/allowed', 'w').write('ok')
checks['scratch_allowed'] = True
checks['env_clean'] = not any('KEY' in k or 'TOKEN' in k or k == 'HOME' for k in os.environ)
print(json.dumps(checks))
""" % (str(secret), str(outside))
            result = self.run(program, {})
            try:
                checks = json.loads(result["stdout"])
                expected = {"read_denied", "write_denied", "network_denied", "exec_denied",
                            "scratch_allowed", "env_clean"}
                if (result["returncode"] or result["reason"] or set(checks) != expected
                        or not all(checks.values()) or outside.exists()):
                    raise ValueError()
            except (ValueError, TypeError):
                raise SandboxUnavailable("sandbox isolation selfcheck failed; execution gate closed") from None
        self.verified = True
        return {"verified": True, "checks": checks, "backend": "sandbox-exec",
                "limits": {"wall_s": self.timeout_s, "output_bytes": self.output_limit,
                           "file_bytes": 16384}, "memory_limit": "not enforced"}


if __name__ == "__main__":
    try:
        print(json.dumps(Sandbox().selfcheck(), sort_keys=True))
    except SandboxUnavailable as error:
        print(str(error))
        raise SystemExit(1)
