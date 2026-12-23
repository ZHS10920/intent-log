"""Spec 013 T-04. Run offline with synthetic Messages, or one approved local pilot."""

import asyncio
import fcntl
import json
import os
import secrets
import shutil
import sqlite3
import sys
import tempfile
import time
import uuid
from pathlib import Path

from examples.orca_daily.project import bind, digest, profile, sha
from examples.orca_daily.tool import encode
from examples.orca_daily.trial import BASE, ROOT, fixture
from experiments.orca_daily_gateway import SYSTEM, Peer
from experiments.orca_daily_tools import Adapter, Gate, Windows
from experiments.orca_gateway import LIMIT, Budget, Refused, check
from experiments.orca_isolation import selfcheck
from intentlog.log import EventLog

ARCHIVE = ROOT / "artifacts/orca-013"
ROLES = "ABC"


def check_bindings(paths, handles, claims):
    check(set(paths) == set(handles) == set(claims) == set(ROLES), "binding_count")
    for k in ("pid", "handle", "cwd"):
        check(len({c[k] for c in claims.values()}) == 3, "duplicate_binding")
    for r, c in claims.items():
        check(
            c["handle"]
            and c["handle"] == handles[r]
            and c["cwd"] == str(paths[r])
            and type(c["pid"]) is int
            and c["pid"] > 1,
            "wrong_binding",
        )


def check_outcome(rows, audit):
    def select(items, name, role=None):
        return [
            i["payload"]
            for i in items
            if i["type"] == name and (not role or i["payload"].get("role") == role)
        ]

    ends = select(rows, "run_finished")
    checks = select(rows, "integration_checked")
    check(
        len(ends) == len(checks) == 1
        and ends[0]["status"] == "complete"
        and not checks[0]["failed_checks"]
        and rows[-1]["type"] == "run_finished",
        "incomplete",
    )
    failed = [p for p in select(rows, "published_bundle_rechecked") if p["failed_checks"]]
    check(
        len(failed) == 1
        and failed[0]["owner"] == "B"
        and failed[0]["failed_checks"] == ["caller.C1"]
        and rows[failed[0]["bundle_seq"] - 1]["type"] == "bundle_published",
        "wrong_failure",
    )
    for name in ("repair_started", "repair_claimed"):
        jobs = select(rows, name)
        check(len(jobs) == 1 and jobs[0]["owner"] == "B", "repair_count")
    check(
        len(select(rows, "tool_acknowledged")) == 4 and len(select(rows, "delivery_received")) == 4,
        "delivery_count",
    )
    for r in ROLES:
        statuses = ["ready"] + dict(A=["published"], B=["repair", "complete"], C=["passed"])[r]
        sent = select(audit, "tool_result", r)
        got = select(audit, "cli_received", r)
        check(
            [p["status"] for p in got] == statuses
            and [p["material"] for p in sent] == [p["material"] for p in got],
            "missing_receipt",
        )
        check(
            len(select(audit, "started", r)) == len(select(audit, "verified", r)) == 1, "identity"
        )
    (start,) = select(audit, "waiting")
    (renewed,) = select(audit, "renewed")
    (repair,) = [p for p in select(audit, "tool_result", "B") if p["status"] == "repair"]
    check(
        renewed["seconds"] >= 29.9
        and start["t"] < renewed["t"] < repair["t"]
        and not any(start["t"] < p["t"] < repair["t"] for p in select(audit, "outbound", "B")),
        "empty_poll",
    )


class Offline:
    def __init__(self, root):
        self.root = root
        self.home = root / ".intent-log"
        self.handles = {r: "offline-" + r for r in ROLES}
        self.children = []
        self.server = None

    def setup(self):
        host = fixture(self.root)
        return host, profile('demo', self.root / 'A', BASE)

    async def prepare(self):
        host, cfg = self.setup()
        self.paths = {r: self.root / r for r in ROLES}
        self.home.mkdir(mode=0o700)
        (self.home / "projects.json").write_text(json.dumps(cfg))
        pick = {r: r for r in ROLES}
        plan = bind(cfg, host, pick)
        self.server = await asyncio.create_subprocess_exec(
            shutil.which("node"),
            str(ROOT / "examples/orca_daily/trial-worker.mjs"),
            stdin=-1,
            stdout=-1,
            env=dict(HOME=str(self.root), PATH="/usr/bin:/bin"),
        )
        self.server.stdin.write(
            encode(dict(project="demo", host=host, pick=pick, digest=digest(plan)))
        )
        first = json.loads(await asyncio.wait_for(self.server.stdout.readline(), 20))
        if 'testEvidence' in first:
            self.record('test_authorized', **first)
            first = json.loads(await asyncio.wait_for(self.server.stdout.readline(), 30))
        check(first["status"] == "running", "offline_start")
        self.run = first["run"]

    async def launch(self, script):
        for role in ROLES:
            child = await asyncio.create_subprocess_exec(
                "/usr/bin/python3",
                "-IB",
                str(script),
                role,
                cwd=self.paths[role],
                env=dict(ORCA_TERMINAL_HANDLE=self.handles[role]),
            )
            self.children.append(child)

    def guard(self):
        check(self.server.returncode in (None, 0), "worker_lost")

    async def cleanup(self):
        for p in self.children:
            await asyncio.wait_for(p.wait(), 12)
        if self.server and self.server.returncode is None:
            if (self.home / "active.json").exists():
                self.server.terminate()
            await asyncio.wait_for(self.server.wait(), 10)


def read_rows(home, run):
    db = sqlite3.connect((home / (run + ".sqlite")).as_uri() + "?mode=ro", uri=True)
    try:
        return [
            dict(seq=s, type=t, payload=json.loads(p))
            for s, t, p in db.execute(
                "SELECT seq,type,payload FROM events WHERE run_id=? ORDER BY seq", (run,)
            )
        ]
    finally:
        db.close()


class Round:
    windows_type = Windows
    adapter_type = Adapter
    verify_outcome = staticmethod(check_outcome)
    ledger = 'pilot'
    budget_type = Budget

    def __init__(self, host, lab, log, send, real, *, limit=LIMIT):
        self.host, self.lab, self.log, self.send, self.real = host, lab, log, send, real
        self.id = secrets.token_hex(8)
        self.start = time.monotonic()
        self.budget = self.budget_type(log, self.id, limit=limit)
        self.gate = Gate()
        self.claims = {}
        self.channels = {}
        self.peers = {}
        self.tasks = []
        self.pids = {}
        self.listener = None
        self.completed = False
        host.record = self.record
        host.log = log

    def record(self, kind, **data):
        self.log.append(self.id, kind, dict(t=time.monotonic() - self.start, **data))
        print(
            kind, data.get("role", ""), data.get("reason", ""), data.get("status", ""), flush=True
        )

    def rows(self):
        return read_rows(self.host.home, self.host.run)

    def guard(self):
        check(not self.budget.stopped and time.monotonic() - self.start < 600, "closed")
        self.host.guard()
        if not (self.host.home / "active.json").exists():
            rows = self.rows()
            check(
                rows
                and rows[-1]["type"] == "run_finished"
                and rows[-1]["payload"]["status"] == "complete",
                "cancelled",
            )

    async def accept(self, reader, writer):
        try:
            data = json.loads(await asyncio.wait_for(reader.readline(), 5))
            role = data.pop("role")
            check(role in ROLES and len(role) == 1 and role not in self.claims, "duplicate")
            self.claims[role] = data
            self.channels[role] = (reader, writer)
        except Exception:
            self.budget.stop()
            writer.close()

    async def supervisor(self, role, port):
        peer = self.peers[role]
        reader, writer = self.channels[role]
        session = str(uuid.uuid4())
        session_hash = sha(session.encode())
        writer.write(
            encode(
                dict(
                    port=port,
                    mcp=peer.mcp,
                    key=peer.key,
                    system=SYSTEM,
                    task=peer.task,
                    session=session,
                )
            )
        )
        started = json.loads(await asyncio.wait_for(reader.readline(), 10))
        pid = started["started"]
        check(type(pid) is int and pid > 1 and pid not in self.pids.values(), "wrong_pid")
        self.pids[role] = pid
        os.kill(pid, 0)
        self.record(
            "started",
            role=role,
            pid=pid,
            session=session_hash,
            supervisor=self.claims[role]["pid"],
            terminal=digest(self.claims[role]["handle"]),
            workspace=digest(str(self.host.paths[role])),
        )
        waiting = asyncio.create_task(reader.readline())
        try:
            while not waiting.done():
                self.guard()
                writer.write(b".")
                await writer.drain()
                await asyncio.wait([waiting], timeout=0.45)
            reply = json.loads(waiting.result())
            check(
                peer.final
                and reply["code"] == 0
                and reply["ok"]
                and reply["session"] == session_hash,
                "cli_incomplete",
            )
            self.record("verified", role=role, pid=pid, session=session_hash)
        finally:
            waiting.cancel()

    async def execute(self):
        host = self.host
        await host.prepare()
        self.record("bound", run=host.run, real=self.real)
        for f in ("orca_daily_child.py", "orca_agent_child.py"):
            shutil.copyfile(Path(__file__).with_name(f), self.lab / f)
        script = self.lab / "orca_daily_child.py"
        windows = {r: self.windows_type(host.paths[r], r) for r in ROLES}
        self.listener = await asyncio.start_unix_server(
            self.accept, str(self.lab / "cli.sock"), limit=4096
        )
        end = time.monotonic() + 30
        await asyncio.wait_for(host.launch(script), 30)
        while len(self.claims) < 3:
            self.guard()
            check(time.monotonic() < end, "binding_timeout")
            await asyncio.sleep(0.1)
        self.listener.close()
        check_bindings(host.paths, host.handles, self.claims)
        # 012 selfcheck probes existing out-of-sandbox canaries for PermissionError.
        for name in ("sample/Orders/.git/HEAD", "sample/Client/api_contract.json", "child.py"):
            target = self.lab / name
            target.parent.mkdir(exist_ok=True, parents=True)
            target.touch(exist_ok=False)
        ports = {}
        for r in ROLES:
            os.kill(self.claims[r]["pid"], 0)
            for d in ("work", "empty"):
                (self.lab / r / d).mkdir(parents=True)
            adapter = self.adapter_type(
                windows[r],
                host.home,
                host.handles[r],
                self.gate,
                self.record,
                self.guard,
                self.rows,
            )
            peer = self.peers[r] = Peer(r, self.budget, self.send, adapter, self.record)
            ports[r] = await peer.start()
            selfcheck(self.lab, ports[r])
        self.guard()
        if self.real:
            check(not self.log.read(self.ledger), "prior_pilot")
            self.log.append(self.ledger, "claimed", dict(run=self.id))
        self.tasks = [asyncio.create_task(self.supervisor(r, ports[r])) for r in ROLES]
        while len(self.pids) < 3:
            for t in self.tasks:
                if t.done():
                    t.result()
                    raise Refused("early_exit")
            await asyncio.sleep(0.05)
        for peer in self.peers.values():
            peer.ready.set()
        await asyncio.gather(*self.tasks)
        for w in windows.values():
            w.verify()
        self.verify_outcome(self.rows(), self.log.read(self.id))
        check(not self.budget.held and sum(self.budget.counts.values()) <= 18, "unsettled")
        self.completed = True

    async def finish(self):
        self.gate.cancel()
        self.budget.stop()
        if self.listener:
            self.listener.close()
        for _, writer in self.channels.values():
            writer.close()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await asyncio.gather(*(p.close() for p in self.peers.values()))
        self.record(
            "meter", counts=self.budget.counts, micro_cny=self.budget.spent, held=self.budget.held
        )
        await self.host.cleanup()
        for _ in range(60):
            if not (self.host.home / "active.json").exists():
                break
            await asyncio.sleep(0.1)
        for pid in self.pids.values():
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                continue
            raise Refused("child_remaining")
        check(
            not any(self.host.home.glob("*.key"))
            and not any(self.host.home.glob("*.sock"))
            and not (self.host.home / "active.json").exists(),
            "coord_cleanup",
        )
        for c in self.claims.values():
            try:
                os.kill(c["pid"], 0)
            except ProcessLookupError:
                continue
            raise Refused("supervisor_remaining")
        self.record("cleaned", complete=self.completed)


async def main(mode):
    os.umask(0o077)
    ARCHIVE.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="il13-") as temp:
        lab = Path(temp)
        if mode == "offline":
            from experiments.orca_daily_fake import respond

            host = Offline(lab / "sample")
            host.root.mkdir()
            send = respond
            log = EventLog(ARCHIVE / "mock.sqlite")
        else:
            lock = (ARCHIVE / "pilot.lock").open("a")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            from experiments.orca_daily_host import Pilot
            from experiments.orca_gateway import deepseek

            send = deepseek(os.environ.pop("DEEPSEEK_API_KEY"))
            host = Pilot(lab)
            log = EventLog(ARCHIVE / "pilot.sqlite")
            check(not log.read("pilot"), "prior_pilot")
        trial = Round(host, lab, log, send, mode == "pilot")
        print(mode, trial.id, flush=True)
        try:
            try:
                await asyncio.wait_for(trial.execute(), 600)
            finally:
                try:
                    await trial.finish()
                except Exception as cleanup:
                    trial.record(
                        "cleanup_failed",
                        reason=str(cleanup)
                        if isinstance(cleanup, Refused)
                        else type(cleanup).__name__,
                    )
                    if trial.completed:
                        raise
        finally:
            if getattr(host, "run", None):
                src = host.home / (host.run + ".sqlite")
                if src.is_file():
                    shutil.copyfile(src, ARCHIVE / (host.run + ".sqlite"))
            log.close()
            if mode == "pilot":
                lock.close()


if __name__ == "__main__":
    if sys.argv[1:] not in (["offline"], ["pilot"]):
        raise SystemExit("expected offline or pilot")
    try:
        asyncio.run(main(sys.argv[1]))
    except Exception as e:
        import traceback

        print(
            [(Path(s.filename).name, s.lineno) for s in traceback.extract_tb(e.__traceback__)[-7:]]
        )
        raise SystemExit(str(e) if isinstance(e, Refused) else type(e).__name__) from None
