"""013 AC-08b–d. Local Git owner and the two operations available to each Claude."""

import asyncio
import json
import os
import time

from examples.orca_daily.project import digest, read_files, sha
from examples.orca_daily.suite import PATHS, suite_hash
from examples.orca_daily.trial import BASE, ROOT, git
from experiments.orca_gateway import check

SUITE = "df47b87d337df63e165c9c766acfce97ce445cc23332600c60c9af8f3ab9485d"
PARTS = {
    "A": [
        ("api", 70, 77, "14ee1ed98e0e57aa7871b564ea6c941e03f7f6b86bce939e825ece3afc97ec49"),
        ("test", 50, 58, "76f0aec6d47bb778cb120d90e1bd6b1e03c873ecc2a2b04ab4a11d9e25a2cde0"),
    ],
    "B": [("caller", 43, 45, "2f4883c2dec58bb11db18d8fd628f0a5ac6dac16efea6c363600518fa90ce18d")],
    "C": [("budget", 29, 29, "d1591f99e5519c24258afe282bc2e4b06af9f738e3f7de17729062363977a912")],
}


class Windows:
    label = "013"
    def __init__(self, path, role):
        self.path, self.role = path, role
        self.branch = git(path, "symbolic-ref", "--short", "HEAD")
        self.head = BASE
        self.commits = {}
        self.fragments = {}
        self.edges = {}
        check(suite_hash() == SUITE and self.branch.startswith("codex/"), "baseline")
        files = read_files(path, BASE, PATHS[role])
        for name, (key, lo, hi, h) in zip(PATHS[role], PARTS[role]):
            lines = files[name].splitlines(keepends=True)
            text = "".join(lines[lo - 1 : hi])
            check(sha(text.encode()) == h, "window_hash")
            self.fragments[key] = text
            self.edges[key] = (name, "".join(lines[: lo - 1]), "".join(lines[hi:]))
        self.verify()

    def verify(self):
        p = self.path
        check(
            git(p, "rev-parse", "HEAD") == self.head
            and git(p, "symbolic-ref", "--short", "HEAD") == self.branch,
            "head_changed",
        )
        keys = git(p, "config", "--name-only", "--list").lower().splitlines()
        check(
            not any(k.startswith(("filter.", "core.fsmonitor", "commit.gpgsign")) for k in keys),
            "git_config",
        )
        check(not git(p, "status", "--porcelain=v1", "--untracked-files=all"), "dirty")
        for key, (name, left, right) in self.edges.items():
            target = p / name
            check(
                target.resolve() == target
                and target.is_file()
                and target.stat().st_nlink == 1
                and target.read_bytes() == (left + self.fragments[key] + right).encode(),
                "source_changed",
            )

    def commit(self, attempt, replacements):
        code = digest(replacements)
        if attempt in self.commits:
            previous, oid = self.commits[attempt]
            check(previous == code, "conflicting_replay")
            return oid
        check(
            attempt == (self.role if not self.commits else "B2" if self.role == "B" else None),
            "stage",
        )
        check(set(replacements) == set(self.edges), "wrong_window")
        self.verify()
        outputs = {}
        for key, text in replacements.items():
            check(
                type(text) is str
                and 0 < len(text.encode()) <= 8192
                and "\0" not in text
                and text != self.fragments[key],
                "invalid_window",
            )
            name, left, right = self.edges[key]
            outputs[name] = left + text + right
        for name, text in outputs.items():
            with open(
                self.path / name, "r+b", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)
            ) as stream:
                stream.write(text.encode())
                stream.truncate()
        git(
            self.path,
            "-c",
            "user.name=Intent Log adapter",
            "commit",
            "-qm",
            self.label + " delivery " + attempt,
            "--only",
            "--",
            *outputs,
        )
        oid = git(self.path, "rev-parse", "HEAD")
        check(
            git(self.path, "rev-parse", "HEAD^") == self.head
            and read_files(self.path, oid, outputs) == outputs,
            "blob_mismatch",
        )
        self.commits[attempt] = (code, oid)
        self.head = oid
        self.fragments = dict(replacements)
        self.verify()
        return oid


class Gate:
    def __init__(self):
        self.release = asyncio.Event()
        self.stopped = False

    def cancel(self):
        self.stopped = True
        self.release.set()

    async def wait(self):
        await self.release.wait()
        check(not self.stopped, "cancelled")


class Adapter:
    def __init__(self, windows, home, handle, gate, record, guard, rows):
        self.w = windows
        self.role = windows.role
        self.gate, self.record, self.guard, self.rows = gate, record, guard, rows
        self.env = dict(
            PATH="/usr/bin:/bin", INTENT_LOG_HOME=str(home), ORCA_TERMINAL_HANDLE=handle
        )
        self.attempt = self.role
        self.basis = None
        self.done = False
        self.responses = {}

    async def tool(self, *args):
        self.guard()
        env = dict(self.env)
        watch = getattr(self, "wait_probe", True) and self.attempt == "B" and args[0] == "deliver"
        if watch:
            env["INTENT_LOG_WAIT_TRACE"] = "1"
        p = await asyncio.create_subprocess_exec(
            str(ROOT / "bin/intent-log"),
            *args,
            env=env,
            cwd=self.w.path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            if watch:
                check(await p.stderr.readline() == b"wait\n", "wait_not_started")
                start = time.monotonic()
                self.record("waiting", role="B")
                check(await p.stderr.readline() == b"wait\n", "wait_interrupted")
                elapsed = time.monotonic() - start
                check(
                    elapsed >= 29.9
                    and any(
                        e["type"] == "bundle_published" and e["payload"]["owner"] == "B"
                        for e in self.rows()
                    ),
                    "old_not_passed",
                )
                self.guard()
                self.record("renewed", role="B", seconds=elapsed)
                self.gate.release.set()
            out, err = await p.communicate()
            check(
                not p.returncode and all(watch and s == b"wait" for s in err.splitlines()),
                "tool_failed",
            )
            return json.loads(out)
        finally:
            if p.returncode is None:
                p.kill()
                await p.wait()

    async def call(self, name, args):
        self.guard()
        key = digest([name, args])
        if key in self.responses:
            return self.responses[key]
        check(not self.done, "closed")
        stage = self.attempt
        start = time.monotonic()
        if name == "sync":
            check(not args and not self.basis, "sync_stage")
            result = await self.tool("sync")
        else:
            check(name == "deliver" and self.basis and args.get("basis") == stage, "wrong_alias")
            parts = {k: v for k, v in args.items() if k != "basis"}
            if stage == "A":
                await self.gate.wait()
                self.record("released", role="A", seconds=time.monotonic() - start)
            self.guard()
            oid = self.w.commit(stage, parts)
            self.record("committed", role=self.role, attempt=stage, oid=oid, windows=digest(parts))
            result = await self.tool("deliver", "--basis", self.basis, "--commit", oid)
        value = self.response(result, name, stage)
        self.record("tool_result", role=self.role, attempt=stage, status=value["status"],
                    material=digest(value), seconds=time.monotonic()-start)
        self.responses[key] = value
        return value

    def response(self, result, name, stage):
        status = result["status"]
        expected = {"A": "published", "B": "repair", "B2": "complete", "C": "passed"}
        check(status == ("ready" if name == "sync" else expected[stage]), "unexpected_status")
        value = dict(status=status)
        if status in ("ready", "repair"):
            if status == "repair":
                check(
                    result["commit"] == self.w.head
                    and result["failed_checks"] == ["caller.C1"]
                    and result["remaining"] == 0,
                    "wrong_repair",
                )
                self.attempt = "B2"
                value.update(failed=["caller.C1"], remaining=0)
            check(result["attempt"] == self.attempt and result["owner"] == self.role, "wrong_owner")
            self.basis = result["basis"]
            value.update(basis=self.attempt, windows=self.w.fragments)
            if self.role == "B":
                expected_api = "through_seq" if status == "repair" else "upto_seq"
                check(
                    result["interface"] == "project_intents(events, " + expected_api + "=None)",
                    "interface",
                )
                value.update(interface=result["interface"])
        else:
            self.done = True
        return value
