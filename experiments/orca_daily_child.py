"""013 T-04. Trusted supervisor copied beside a private socket, outside the checkout."""

import hashlib
import json
import os
import select
import signal
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from orca_agent_child import command, send, stop_group


def execute(channel, job, work):
    args, env = command(work, job["port"], job["key"])
    env.update(
        IL_MCP_TOKEN=job["mcp"], MCP_TOOL_TIMEOUT="180000", CLAUDE_CODE_SKIP_PROMPT_HISTORY="1"
    )
    config = {
        "mcpServers": {
            "intent": dict(
                type="http",
                url=env["ANTHROPIC_BASE_URL"] + "/mcp",
                headers={"Authorization": "Bearer ${IL_MCP_TOKEN}"},
            )
        }
    }
    args[args.index("--tools") + 1] = ""
    args[args.index("--allowedTools") + 1] = "mcp__intent__sync,mcp__intent__deliver"
    args[args.index("--permission-mode") + 1] = "dontAsk"
    args[-1] = job["system"]
    args.extend(["--mcp-config", json.dumps(config), "--session-id", job["session"]])
    proc = subprocess.Popen(
        args, cwd=work, env=env, start_new_session=True, stdin=-1, stdout=-1, stderr=-1
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            send(channel, started=proc.pid)
            pending = pool.submit(proc.communicate, job["task"].encode())
            last = time.monotonic()
            end = last + 420
            while not pending.done():
                if select.select([channel], [], [], 0.1)[0]:
                    data = channel.recv(256)
                    if not data or data.strip(b"."):
                        raise RuntimeError()
                    last = time.monotonic()
                if time.monotonic() > min(end, last + 8):
                    raise TimeoutError()
            raw, err = pending.result()
        finally:
            stop_group(proc)
            proc.wait()
    result = dict(code=proc.returncode, ok=False, stdout=len(raw), stderr=len(err))
    try:
        msg = json.loads(raw)
        result.update(
            ok=not msg["is_error"]
            and msg["result"].strip() == "DONE"
            and msg["session_id"] == job["session"],
            session=hashlib.sha256(msg["session_id"].encode()).hexdigest(),
        )
    except (TypeError, ValueError, AttributeError, KeyError):
        pass
    return result


def main():
    role = sys.argv[1]
    handle = os.environ["ORCA_TERMINAL_HANDLE"]
    os.environ.clear()
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(30)
        channel.connect(str(HERE / "cli.sock"))
        send(channel, role=role, handle=handle, cwd=os.getcwd(), pid=os.getpid())
        job = json.loads(channel.makefile("rb", buffering=0).readline(8192))
        print("Intent Log ·", role, "· Claude Code", flush=True)
        reply = execute(channel, job, HERE / role / "work")
        send(channel, **reply)
        print("Intent Log ·", role, "· exit", reply["code"], flush=True)


if __name__ == "__main__":
    for s in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(s, lambda *_: sys.exit(1))
    try:
        main()
    except Exception:
        sys.exit(1)
