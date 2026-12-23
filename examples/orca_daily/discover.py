"""014. Bounded, read-only analysis of local commits, separate from coordination."""

import io
import json
import re
import resource
import signal
import sys
import unicodedata
from pathlib import Path

from .call_rules import VERSION, analyze
from .project import Rejected, common, digest, git, identity, line, require

LIMITS = dict(files=2000, blob=256 * 1024, total=16 * 1024 * 1024, items=100, seconds=15)
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
REGULAR = {"100644", "100755"}


def snapshot(message):
    host = message["host"]
    rows = sorted(host["workspaces"], key=lambda w: w["id"])
    require(host["truncated"] is False and len(rows) in (2, 3) and message["project"], "binding")
    require(all(len({r[k] for r in rows}) == len(rows) for k in ("id", "path")), "duplicate")
    repo = None
    heads = {}
    branches = set()
    for row in rows:
        require(
            row["kind"] == "worktree"
            and row["hostId"] == "local"
            and row["projectId"] == message["project"]
            and row["id"],
            "binding",
        )
        path = Path(row["path"])
        require(path.is_absolute() and path.resolve() == path, "unsafe_path")
        repo = repo or common(path)
        require(Path(repo).resolve() == Path(repo), "unsafe_path")
        branch = row["branch"].removeprefix("refs/heads/")
        require(branch and branch not in branches, "duplicate_branch")
        branches.add(branch)
        oid = identity(dict(row, branch=branch), dict(common=repo))
        require(OID.fullmatch(oid), "invalid_head")
        heads[row["id"]] = oid
    return rows, heads, repo


def merge_base(path, oids):
    bases = line(path, "merge-base", "--all", "--octopus", *oids).splitlines()
    require(len(bases) == 1 and OID.fullmatch(bases[0]), "ambiguous_base")
    base = bases[0]
    if line(path, "rev-parse", "--is-shallow-repository") == "true":
        # Any shallow boundary reachable from these heads must be at or below base.
        boundary = Path(common(path)) / "shallow"
        require(
            boundary.is_file() and not boundary.is_symlink() and boundary.stat().st_size <= 65536,
            "shallow",
        )
        for oid in boundary.read_text().splitlines():
            require(OID.fullmatch(oid) and line(path, "merge-base", base, oid) == oid, "shallow")
    return base


def changes(path, base, heads):
    touched = {}
    for owner, oid in heads.items():
        if oid == base:
            continue
        raw = git(
            path,
            "diff-tree",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--ignore-submodules=none",
            "-r",
            "--raw",
            "-z",
            base,
            oid,
            "--",
        ).split(b"\0")
        for meta, name in zip(raw[::2], raw[1::2]):
            name = name.decode()
            require(name not in touched, "overlap")
            before, mode, _, ref, kind = meta.decode().split()
            touched[name] = (owner, mode, ref, kind, before[1:])
    return touched


def sources(path, base, touched):
    gaps = []
    old = {}
    names = {}

    def remember(name):
        alias = unicodedata.normalize("NFC", name).casefold()
        require(names.setdefault(alias, name) == name, "path_alias")
        require(not any(unicodedata.category(c) in ("Cc", "Cf") for c in name), "unsafe_path")

    def gap(name, reason):
        gaps.append(dict(path=name, line=0, reason=reason))

    for entry in git(path, "ls-tree", "-rz", base).split(b"\0"):
        if not entry:
            continue
        meta, raw = entry.split(b"\t", 1)
        name = raw.decode()
        remember(name)
        mode, _, oid = meta.decode().split()
        if mode not in REGULAR:
            gap(name, "non_regular")
        elif name.endswith(".py"):
            old[name] = oid
    new = dict(old)
    owners = {}
    for name, (owner, mode, oid, kind, before) in sorted(touched.items()):
        remember(name)
        if kind == "D" or mode not in REGULAR or before not in REGULAR | {"000000"}:
            new.pop(name, None)
            gap(name, "deleted_or_renamed" if kind == "D" else "non_regular")
        elif name.endswith(".py"):
            new[name] = oid
            owners[name] = owner
        else:
            gap(name, "non_python_change")
    require(len(old.keys() | new.keys()) <= LIMITS["files"], "file_limit")
    ids = sorted(set(old.values()) | set(new.values()))
    if not ids:
        return {}, {}, {}, gaps, 0
    require(all(OID.fullmatch(i) for i in ids), "object")
    request = ("\n".join(ids) + "\n").encode()
    meta = git(path, "cat-file", "--batch-check", stdin=request).splitlines()
    require(len(meta) == len(ids), "object")
    sizes = {}
    for oid, row in zip(ids, meta):
        parts = row.decode().split()
        require(len(parts) == 3 and parts[:2] == [oid, "blob"], "missing_blob")
        sizes[oid] = int(parts[2])
        require(0 <= sizes[oid] <= LIMITS["blob"], "blob_limit")
    total = sum(sizes.values())
    require(total <= LIMITS["total"], "byte_limit")
    stream = io.BytesIO(git(path, "cat-file", "--batch", stdin=request))
    blobs = {}
    for oid, header in zip(ids, meta):
        require(stream.readline() == header + b"\n", "object_changed")
        blobs[oid] = stream.read(sizes[oid])
        require(stream.read(1) == b"\n", "object_changed")
    return (
        {k: blobs[v] for k, v in old.items()},
        {k: blobs[v] for k, v in new.items()},
        owners,
        gaps,
        total,
    )


def registered_pick(message, path, base, touched):
    # Only suggest a mapping for an exact trusted profile. Never run status,
    # tests or filters for discovery. Formal preview rechecks admission.
    from .host import configs
    from .project import profile
    from .tool import home

    try:
        project = message["project"]
        matches = [c for c in configs(home(create=False)) if c["project"] == project]
        if len(matches) != 1 or matches[0] != profile(project, path, base):
            return None
        pick = {}
        for row in message["host"]["workspaces"]:
            files = {name for name, (owner, *_) in touched.items() if owner == row["id"]}
            roles = [k for k, v in matches[0]["paths"].items() if files and files.issubset(v)]
            if len(roles) != 1 or roles[0] in pick:
                return None
            pick[roles[0]] = row["id"]
        if set(pick) in ({"A", "B"}, {"A", "B", "C"}):
            return pick
    except (Rejected, ValueError, TypeError, KeyError, OSError, RecursionError):
        return None


def evaluate(path, base, heads, cache=None, metrics=None, touched=None):
    if touched is None:
        touched = changes(path, base, heads)
    if not touched:
        return dict(
            status="empty",
            parsed=0,
            files=0,
            bytes=0,
            counts={},
            rules=[],
            tests=[],
            gaps=[],
            behavior=[],
        )
    old, new, owners, gaps, total = sources(path, base, touched)
    result = analyze(old, new, owners, cache, metrics)
    result["gaps"] = gaps + result["gaps"]
    result.update(files=len(new), bytes=total)
    counts = {k: len(result[k]) for k in ("rules", "gaps", "tests", "behavior")}
    counts["failed"] = sum(r["matrix"][-1] == "0" for r in result["rules"])
    result.update(
        counts=counts,
        status="findings"
        if counts["failed"]
        else "partial"
        if counts["gaps"]
        else "matched"
        if counts["rules"]
        else "no_rules",
    )
    left = LIMITS["items"]
    remaining = 46000
    for key in ("rules", "tests", "gaps", "behavior"):
        kept = []
        for row in result[key]:
            size = len(json.dumps(row).encode())
            if not left or size > remaining:
                result["truncated"] = True
                break
            kept.append(row)
            left -= 1
            remaining -= size
        result[key] = kept
    return result


class Scanner:
    def __init__(self):
        self.cache = {}
        self.last = None
        self.selection = None

    def scan(self, message):
        try:
            rows, heads, repo = snapshot(message)
            scope = digest([rows, repo])
            if self.selection != scope:
                self.cache.clear()
                self.last = None
                self.selection = scope
            path = rows[0]["path"]
            base = merge_base(path, list(heads.values()))
            key = digest(["014.1", VERSION, LIMITS, scope, base, heads])
            if self.last and key == self.last["digest"]:
                require(snapshot(message) == (rows, heads, repo), "stale")
                return dict(self.last, parsed=0)
            if message.get("probe"):
                return dict(status="changed", digest=key, parsed=0)
            touched = changes(path, base, heads)
            result = evaluate(path, base, heads, self.cache, touched=touched)
            result["pick"] = registered_pick(message, path, base, touched)
            require(snapshot(message) == (rows, heads, repo), "stale")
            for template, items in zip(VERSION, ("rules", "tests")):
                for item in result[items]:
                    item["id"] = digest([key, template, item])
            result.update(
                base=base,
                heads=heads,
                digest=key,
                parser=VERSION[2],
                templates=VERSION[:2],
                shared=any(h == base for h in heads.values()),
            )
            self.last = result
            return result
        except Rejected as error:
            return dict(status="refused", reason=str(error), files=0, limits=LIMITS)
        except MemoryError:
            return dict(status="refused", reason="memory_limit")
        except (
            UnicodeError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OSError,
            RuntimeError,
        ):
            return dict(status="refused", reason="snapshot_unavailable")


def main():
    # Worker also enforces a wall deadline and terminates the whole child group.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
    scanner = Scanner()
    while True:
        signal.alarm(30)
        raw = sys.stdin.buffer.readline(131072)
        if not raw:
            return
        signal.alarm(LIMITS["seconds"])
        result = scanner.scan(json.loads(raw))
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
