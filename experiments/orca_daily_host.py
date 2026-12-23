"""013 AC-08a/e. Scoped CLI operations against an already running local Orca."""

import asyncio
import json
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

from examples.orca_daily.project import digest, profile, sha
from examples.orca_daily.trial import BASE, ROOT, git
from experiments.orca_gateway import Refused, check
from experiments.orca_probe_run import terminal_audit

PARENT = Path.home() / ".codex/worktrees"
NAME = "il013-20261217"
PROJECT = PARENT / NAME / "intent-log"
PATHS = {r: PARENT / (NAME + "-" + r) / "intent-log" for r in "ABC"}
PLUGIN = "intent-log-pilot-013"
APP = Path("/Applications/Orca.app/Contents")
CLI = APP / "Resources/app.asar.unpacked/out/cli/index.js"
PROFILE = Path.home() / "Library/Application Support/orca"
META = PROFILE / "orca-runtime.json"


def prepare_copy():
    """Make one independent shallow local snapshot. Do not add a remote."""
    os.umask(0o077)
    check(PARENT.resolve() == PARENT and PARENT.is_dir(), "worktree_parent")
    for p in [PROJECT, *PATHS.values()]:
        check(not p.parent.exists() and not p.parent.is_symlink(), "already_exists")
    PROJECT.mkdir(parents=True)
    git(PROJECT, "init", "-q", "-b", "codex/il013-base")
    git(PROJECT, "fetch", "--quiet", "--no-tags", "--depth=1", str(ROOT), BASE)
    git(PROJECT, "switch", "-qc", "codex/il013-snapshot", BASE)
    for role, path in PATHS.items():
        path.parent.mkdir()
        git(PROJECT, "worktree", "add", "-qb", "codex/il013-" + role, str(path), BASE)
        print(path)
    verify_copy()


def verify_copy():
    check(
        not git(PROJECT, "remote")
        and not (PROJECT / ".git/objects/info/alternates").exists()
        and git(PROJECT, "rev-list", "--all") == BASE,
        "wrong_copy",
    )
    for path in [PROJECT, *PATHS.values()]:
        check(
            path.resolve() == path
            and git(path, "rev-parse", "HEAD") == BASE
            and git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
            == str(PROJECT / ".git")
            and not git(path, "status", "--porcelain"),
            "dirty_copy",
        )
        check(
            not any((path / name).exists() for name in (".orca", "orca.json", ".envrc", ".claude")),
            "startup",
        )


def identity():
    meta = json.loads(META.read_text())
    pid = meta["pid"]
    pids = subprocess.check_output(["/usr/bin/pgrep", "-x", "Orca"], text=True).split()
    check(pids == [str(pid)] and PROFILE.resolve() == PROFILE, "not_single_host")
    stamp = subprocess.check_output(
        ["/bin/ps", "-p", str(pid), "-o", "lstart=,comm="], text=True
    ).strip()
    check(stamp.endswith("/Orca.app/Contents/MacOS/Orca"), "not_desktop")
    return pid, digest([stamp, meta["runtimeId"], meta["startedAt"], str(PROFILE)])


class Pilot:
    checkout,workspaces,plugin_id,base = PROJECT,PATHS,PLUGIN,BASE
    prefix='codex/il013-'
    suite='projection-v1'

    def verify_workspace(self):
        verify_copy()

    def configuration(self):
        return profile(self.project,self.paths['A'],self.base)

    def authorize_tests(self,review,data):
        check(review['suite']==self.suite,'suite_drift')

    def __init__(self, lab):
        self.lab = lab
        self.home = lab / "state"
        self.home.mkdir(mode=0o700)
        self.plugin = lab / "trusted/plugins/orca"
        self.paths = dict(self.workspaces)
        self.handles = {}
        self.loaded = False
        self.added = False
        self.run = None
        self.node = shutil.which("node")
        self.identity = identity()
        self.snapshot = {}
        self.watch = None
        check(
            plistlib.loads((APP / "Info.plist").read_bytes())["CFBundleShortVersionString"]
            == "1.4.311",
            "version",
        )

    def guard(self):
        check(identity() == self.identity, "host_lost")
        if self.watch and self.watch.done():
            self.watch.result()
            raise Refused("monitor_stopped")

    def cli(self, *args, approval=False):
        check(identity() == self.identity, "host_lost")
        # No lifecycle or profile operations. The packaged Node CLI only contacts the local runtime.
        allowed = {
            "repo list",
            "repo add",
            "repo set",
            "repo hide",
            "repo unhide",
            "window list",
            "terminal list",
            "terminal create",
            "plugin list",
            "plugin dev",
            "worktree list",
        }
        check(" ".join(args[:2]) in allowed, "unexpected_command")
        result = subprocess.run(
            [self.node, str(CLI), *args, "--json"],
            capture_output=True,
            timeout=20,
            env=dict(HOME=str(Path.home()), PATH="/usr/bin:/bin", ORCA_USER_DATA_PATH=str(PROFILE)),
        )
        check(identity() == self.identity, "host_changed")
        obj = json.loads(result.stdout)
        if obj.get("ok"):
            return obj["result"]
        err = obj.get("error", {})
        if approval and err.get("code") == "approval_required":
            return err.get("data", {})
        raise Refused("orca_" + args[0] + "_" + str(err.get("code", "error"))[:50])

    def inventory(self):
        windows = self.cli("window", "list")["windows"]
        terms = self.cli("terminal", "list", "--limit", "200")
        check(terms["truncated"] is False, "truncated")
        return {w["windowKey"] for w in windows}, terms["terminals"]

    def plugins(self):
        return [
            p
            for p in self.cli("plugin", "list")["plugins"]
            if p["pluginKey"].split(".")[-1] == self.plugin_id
        ]

    def repos(self):
        return [r for r in self.cli("repo", "list")["repos"] if r["path"] == str(self.checkout)]

    def request(self, op, **fields):
        return self.cli(
            "plugin",
            "dev",
            "request",
            str(self.plugin),
            "daily",
            "--panel",
            "daily",
            "--data",
            json.dumps(dict(op=op, **fields)),
        )["result"]

    def copy_plugin(self):
        root = self.plugin.parents[1]
        for directory in (
            "intentlog",
            "examples",
            "examples/orca_daily",
            "experiments",
            "plugins/orca",
            "bin",
        ):
            (root / directory).mkdir(parents=True, exist_ok=True)
        for pat in (
            "intentlog/*.py",
            "examples/*.py",
            "examples/orca_daily/*.py",
            "experiments/__init__.py",
            "experiments/local_repair_sandbox.py",
            "plugins/orca/*.mjs",
            "plugins/orca/*.tsx",
            "plugins/orca/*.ts",
            "plugins/orca/orca-plugin.json",
            "bin/intent-log",
        ):
            for src in ROOT.glob(pat):
                check(not src.is_symlink(), "trusted_source")
                dst = root / src.relative_to(ROOT)
                shutil.copyfile(src, dst)
                if src.name == "intent-log":
                    dst.chmod(0o700)
                if src.name == "orca-plugin.json":
                    m = json.loads(src.read_text())
                    check(
                        m["capabilities"] == [dict(kind="workspace:read")]
                        and m["execution"] == "trusted-worker",
                        "manifest",
                    )
                    m.update(id=self.plugin_id, name=self.plugin_id)
                    dst.write_text(json.dumps(m))
                if src.name == "daily.mjs":
                    line = "HOME:homedir()"
                    check(src.read_text().count(line) == 1, "bridge_changed")
                    dst.write_text(
                        src.read_text().replace(
                            line, line + ",INTENT_LOG_HOME:" + json.dumps(str(self.home))
                        )
                    )
                self.snapshot[dst] = sha(dst.read_bytes())
        self.record(
            "snapshot",
            files=len(self.snapshot),
            source=digest({str(k.relative_to(root)): v for k, v in self.snapshot.items()}),
        )

    def check_snapshot(self):
        check(
            all(not p.is_symlink() and sha(p.read_bytes()) == h for p, h in self.snapshot.items()),
            "snapshot_drift",
        )

    def install(self):
        self.copy_plugin()
        check(not self.plugins(), "plugin_collision")
        self.loaded = True
        args = ("plugin", "dev", "load", str(self.plugin))
        req = self.cli(*args, approval=True)
        if "approvalFingerprint" in req:
            grants = req["grants"]
            check(
                req["isDev"]
                and req["pluginKey"].split(".")[-1] == self.plugin_id
                and grants["execution"] == "trusted-worker"
                and [x["kind"] for x in grants["capabilities"]] == ["workspace:read"],
                "wrong_grants",
            )
            self.check_snapshot()
            self.cli(*args, "--approve", req["approvalFingerprint"])
        self.check_snapshot()
        found = self.plugins()
        check(
            len(found) == 1
            and found[0]["isDev"]
            and found[0]["execution"] == "trusted-worker"
            and not found[0]["needsReconsent"],
            "plugin_missing",
        )

    def find(self):
        result = self.request("catalog")
        check("workspaces" in result, "catalog_" + str(result.get("reason", "unavailable")))
        rows = self.cli("worktree", "list", "--repo", "path:" + str(self.checkout), "--limit", "20")
        check(not rows.get("truncated", False), "truncated_worktrees")
        pick = {}
        for role, path in self.paths.items():
            branch = self.prefix + role
            match = [
                w
                for w in rows["worktrees"]
                if w.get("path") == str(path)
                and w.get("branch", "").removeprefix("refs/heads/") == branch
            ]
            panel = [
                w
                for w in result["workspaces"]
                if w["projectId"] == self.project
                and w["branch"].removeprefix("refs/heads/") == branch
            ]
            if len(match) != 1 or len(panel) != 1:
                return None
            pick[role] = panel[0]["id"]
        return pick

    async def prepare(self):
        self.verify_workspace()
        self.before, terms = self.inventory()
        self.original = {t["handle"] for t in terms}
        self.record(
            "existing",
            pid=self.identity[0],
            runtime=self.identity[1],
            windows=len(self.before),
            terminals=len(terms),
        )
        check(self.before and not self.plugins(), "not_ready")
        repos = self.repos()
        selector = "path:" + str(self.checkout)
        if not repos:
            self.cli("repo", "add", "--path", str(self.checkout), "--kind", "git")
            self.added = True
        else:
            check(
                len(repos) == 1
                and repos[0].get("hiddenAt")
                and any(
                    e["type"] == "registered" and e["payload"]["project"] == repos[0]["id"]
                    for e in self.log.read("setup")
                ),
                "existing_project",
            )
            self.cli("repo", "unhide", "--repo", selector)
            self.added = True
        repos = self.repos()
        check(len(repos) == 1, "project_missing")
        self.project = repos[0]["id"]
        self.log.append("setup", "registered", dict(project=self.project))
        self.record("registered")
        cfg = self.configuration()
        (self.home / "projects.json").write_text(json.dumps(cfg))
        self.install()
        self.record("plugin_loaded")
        pick = self.find()
        if not pick:
            self.cli("repo", "set", "--repo", selector, "--external-worktree-visibility", "show")
            for _ in range(8):
                await asyncio.sleep(0.6)
                pick = self.find()
                if pick:
                    break
        check(pick, "missing_worktrees")
        data = dict(project=self.project, pick=pick)
        review = self.request("preview", **data)
        check(
            review.get("base") == self.base
            and set(review["heads"].values()) == {self.base}
            and review["suite"] == self.suite,
            "preview_" + str(review.get("reason", "failed")),
        )
        self.record("preview", binding=review["digest"])
        self.authorize_tests(review, data)
        state = self.request("start", digest=review["digest"], **data)
        self.run = state.get("run")
        check(self.run and state["status"] == "starting", "not_started")
        for _ in range(20):
            await asyncio.sleep(0.5)
            state = self.request("status")
            check(
                state.get("run") == self.run and state["status"] in ("starting", "running"),
                "preflight_" + str(state.get("reason", "unknown")),
            )
            if state["status"] == "running" and (self.home / "active.json").exists():
                break
        binding = json.loads((self.home / "active.json").read_text())
        check(
            binding == dict(run=self.run, paths={r: str(p) for r, p in self.paths.items()}),
            "binding_changed",
        )
        windows, terms = self.inventory()
        check(
            windows == self.before
            and not [t for t in terms if t["worktreePath"] in binding["paths"].values()],
            "startup_side_effects",
        )
        self.check_snapshot()

    async def monitor(self):
        while True:
            state = await asyncio.to_thread(self.request, "status")
            check(
                state.get("run") == self.run and state.get("status") in ("running", "complete"),
                "host_cancelled",
            )
            if state["status"] == "complete":
                self.completed = True
            await asyncio.sleep(1)

    async def launch(self, script):
        check(
            script.parent == self.lab
            and script.name == "orca_daily_child.py"
            and str(script)
            .replace("/", "")
            .replace("-", "")
            .replace(".", "")
            .replace("_", "")
            .isalnum(),
            "script_path",
        )
        for r, path in self.paths.items():
            check(self.request("status")["status"] == "running", "stopping")
            result = self.cli(
                "terminal",
                "create",
                "--worktree",
                "path:" + str(path),
                "--title",
                self.plugin_id + " " + r,
                "--command",
                "exec /usr/bin/python3 -IB " + str(script) + " " + r,
            )
            handle = result["terminal"]["handle"]
            check(
                handle and handle not in self.original and handle not in self.handles.values(),
                "terminal_reuse",
            )
            self.handles[r] = handle
            self.record("terminal_created", role=r, terminal=digest(handle))
            await asyncio.sleep(0.1)
        windows, terms = self.inventory()
        check(windows == self.before, "new_window")
        trees = self.cli("worktree", "list", "--repo", "path:" + str(self.checkout), "--limit", "20")
        for r, h in self.handles.items():
            (term,) = [t for t in terms if t["handle"] == h]
            (tree,) = [t for t in trees["worktrees"] if t["path"] == str(self.paths[r])]
            check(
                term["connected"]
                and term["worktreePath"] == str(self.paths[r])
                and term["worktreeId"] == tree["id"],
                "terminal_mismatch",
            )
        self.watch = asyncio.create_task(self.monitor())

    async def cleanup(self):
        errors = []
        if self.watch:
            self.watch.cancel()
            await asyncio.gather(self.watch, return_exceptions=True)
            self.watch = None
        if self.run:
            try:
                state = self.request("status")
                if state.get("run") == self.run and state["status"] in (
                    "running",
                    "starting",
                    "stopping",
                ):
                    self.request("cancel", run=self.run)
                for _ in range(40):
                    if not (self.home / "active.json").exists():
                        break
                    await asyncio.sleep(0.25)
                self.record("host_result", status=self.request("status")["status"])
            except Exception:
                errors.append("status")
        if self.loaded:
            try:
                if self.plugins():
                    self.cli("plugin", "dev", "unload", str(self.plugin))
                check(not self.plugins(), "still_loaded")
                self.record("unloaded")
            except Exception:
                errors.append("unload")
        if self.added:
            try:
                self.cli("repo", "hide", "--repo", "path:" + str(self.checkout))
                check(self.repos()[0].get("hiddenAt"), "not_hidden")
                self.record("hidden")
            except Exception:
                errors.append("hide")
        if hasattr(self, "before"):
            for _ in range(18):
                windows, terms = self.inventory()
                audit = terminal_audit(
                    terms, {str(p) for p in self.paths.values()}, set(self.handles.values())
                )
                if not audit["remaining"]:
                    break
                await asyncio.sleep(0.5)
            kept = self.original.issubset({t["handle"] for t in terms})
            self.record(
                "inventory",
                pid=self.identity[0],
                windows=len(windows),
                terminals=len(terms),
                inactive=audit["inactive"],
                remaining=len(audit["remaining"]),
                preserved=kept,
            )
            if windows != self.before or audit["remaining"] or not kept:
                errors.append("inventory")
        check(not errors, "cleanup_" + "_".join(errors))
