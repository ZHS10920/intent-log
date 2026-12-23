"""014 T-04. Offline measurements against frozen labels, with no host or GUI."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter
from timeit import timeit

from examples.orca_daily.call_rules import collect, compare, index_file
from examples.orca_daily.discover import changes, evaluate, line, merge_base, sources
from examples.orca_daily.project import profile
from examples.orca_daily.trial import BASE, ROOT, edit, fixture, git
from tests.discovery_cases import CASES, HOLDOUT, UNKNOWN
from tests.test_orca_discovery import Discovery, rule, sample


def emit(label, **data):
    print(label, json.dumps(data, sort_keys=True), flush=True)


def worker(host, formal=False):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve() / ".intent-log"
        if formal:
            folder.mkdir(mode=0o700)
            config = profile("demo", host["workspaces"][0]["path"], BASE)
            (folder / "projects.json").write_text(json.dumps([config]))
        before = list(folder.glob("*"))
        result = subprocess.run(
            [shutil.which("node"), str(ROOT / "examples/orca_daily/discovery-trial.mjs")],
            input=json.dumps(dict(host=host, formal=formal)),
            text=True,
            stdout=subprocess.PIPE,
            check=True,
            timeout=35,
            cwd=ROOT,
            env={"PATH": "/usr/bin:/bin", "HOME": str(folder.parent)},
        )
        assert list(folder.glob("*")) == before and folder.exists() == formal
        return json.loads(result.stdout)


def comparison(label, path, heads, targets, expected, fail_files):
    base = merge_base(path, list(heads.values()))
    old, new, _, _, _ = sources(path, base, changes(path, base, heads))
    start = perf_counter()
    cache = {raw: index_file(raw) for raw in set(old.values()) | set(new.values())}
    units = {k: cache[v] for k, v in new.items()}
    before, old_calls, _ = collect({k: cache[v] for k, v in old.items()}, set())
    after, calls, _ = collect(units, set())
    index_ms = round(1000 * (perf_counter() - start), 2)
    modules = {s.rsplit(".", 1)[0] for s in targets}

    def imports():
        return {p for p, u in units.items() for m, _, _ in u["imports"].values() if m in modules}

    def called():
        return [(key, c) for key, g in calls.items() if key[2] in targets for c in g]

    def failed():
        result = []
        for key, c in called():
            symbol = key[2]
            prior = old_calls.get(key, [])
            q0 = (
                prior[0]
                if len(prior) == 1
                else next((t for t in prior if t["code"] == c["code"]), None)
            )
            outcome = compare(before[symbol][1]["params"], after[symbol][1]["params"], q0, c)
            if outcome["matrix"].endswith("0"):
                result.append((key, c))
        return result

    timings = [round(timeit(f, number=100) * 10000, 2) for f in (imports, called, failed)]
    paths = [imports(), {k[0] for k, _ in called()}, {k[0] for k, _ in failed()}]
    out = evaluate(path, base, heads)
    rows = [r for r in out["rules"] if r["symbol"] in targets]
    assert not out.get("truncated")
    assert len(rows) == len(called()) == expected[0]
    assert len(failed()) == out["counts"]["failed"] == expected[1]
    assert paths[2] == fail_files
    emit(
        label,
        index_ms=index_ms,
        increment_us=timings,
        files=[len(p) for p in paths],
        false_files=[len(p - fail_files) for p in paths],
        sites=[None, len(called()), len(failed())],
        gaps=out["counts"]["gaps"],
        tests=out["counts"]["tests"],
    )
    return rows, out["tests"]


def archived():
    path = Path.home() / ".codex/worktrees/il013-20261217/intent-log"
    for b, expected in [("276efa5", "1100"), ("86bc6d4", "1001")]:
        heads = {k: line(path, "rev-parse", v) for k, v in zip("ABC", ["b06868f", b, "3beda31"])}
        assert merge_base(path, list(heads.values())) == BASE
        fails = {"intentlog/coordinator.py"} if b == "276efa5" else set()
        rows, tests = comparison(
            b, path, heads, {"intentlog.log.project_intents"}, (4, len(fails)), fails
        )
        (caller,) = [r for r in rows if r["caller"] == "B"]
        assert caller["matrix"] == expected and caller["line"] == 45 and caller["provider"] == "A"
        assert all(r["caller"] != "C" for r in rows)
        for t in (
            "test_concurrency_based_on_and_projection",
            "test_projection_only_contains_prior_commits",
        ):
            assert any(item["name"].endswith(t) for item in tests)
    host = dict(
        truncated=False,
        workspaces=[
            dict(
                id=r,
                branch="codex/il013-" + r,
                hostId="local",
                kind="worktree",
                projectId="demo",
                path=str(path.parent.parent / ("il013-20261217-" + r) / "intent-log"),
            )
            for r in "ABC"
        ],
    )
    for row in host["workspaces"]:
        assert line(row["path"], "rev-parse", "HEAD") == heads[row["id"]]
    for _ in range(3):
        record = worker(host)
        emit("cold", **record)
        assert record["coldMs"] <= 5000 and not record["failed"]


def second(root):
    host = fixture(root)
    host["workspaces"].pop()
    heads = {}
    for branch, file, old, new in [
        ("A", "intentlog/budget.py", "scan_limit", "total_limit"),
        (
            "B",
            "experiments/sweep_k.py",
            ", scan_budget, estimates, run_budget)",
            ", scan_budget, list(estimates), run_budget)",
        ),
    ]:
        f = root / branch / file
        assert old in f.read_text()
        f.write_text(f.read_text().replace(old, new))
        git(root / branch, "commit", "-qam", "budget")
        heads[branch] = git(root / branch, "rev-parse", "HEAD")
    rows, tests = comparison(
        "budget",
        root / "A",
        heads,
        {"intentlog.budget.require_budget"},
        (7, 3),
        {"tests/test_budget.py"},
    )
    assert sum(r["caller"] == "B" for r in rows) == 1
    assert all(r["caller"] is None for r in rows if r["matrix"][-1] == "0")
    assert any(t["name"].endswith("test_over_budget_refuses_before_request") for t in tests)


def holdout(root):
    def docs(version):
        api, caller = [], ["import studio.print as ink"]
        for i, (name, p0, p1, q0, q1, _, _) in enumerate(HOLDOUT):
            api.append(f"def {name}({p1 if version else p0}): return 3")
            if i % 2:
                caller.append(f"from studio.print import {name} as local_{i}")
            call = f"local_{i}" if i % 2 else "ink." + name
            caller.append(f"def job_{i}(): return {call}({q1 if version else q0})")
        return {"studio/print.py": "\n".join(api), "label/print.py": "\n".join(caller)}

    old = docs(False)
    old.update(
        {
            "studio/__init__.py": "",
            "label/__init__.py": "",
            "label/unused.py": "from studio.print import copper",
        }
    )
    new = docs(True)
    msg = sample(
        root,
        old,
        {
            "press": {"studio/print.py": new["studio/print.py"]},
            "book": {"label/print.py": new["label/print.py"]},
            "other": {"studio/notes.py": "pages = 2"},
        },
    )
    heads = {w["id"]: line(w["path"], "rev-parse", "HEAD") for w in msg["host"]["workspaces"]}
    rows, _ = comparison(
        "holdout",
        root / "repo",
        heads,
        {"studio.print." + r[0] for r in HOLDOUT},
        (4, 2),
        {"label/print.py"},
    )
    actual = {r["symbol"].split(".")[-1]: (r["matrix"], r["cause"]) for r in rows}
    emit("holdout_labels", **actual)
    assert actual == {r[0]: r[-2:] for r in HOLDOUT}
    emit("unconfigured", **worker(msg["host"]))


def main():
    Discovery().test_unknown()
    for row in CASES:
        (item,) = rule(row)["rules"]
        assert (item["matrix"], item["cause"]) == row[-2:]
    emit(
        "fixed",
        fail=sum(r[-2][-1] == "0" for r in CASES),
        match=sum(r[-2][-1] == "1" for r in CASES),
        abstain=len(UNKNOWN),
    )
    archived()
    with tempfile.TemporaryDirectory() as tmp:
        second(Path(tmp).resolve())
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        host = fixture(root)
        host["workspaces"].pop()
        edit(root / "A", "migrate")
        edit(root / "B", "repair")
        emit("registered", **worker(host, True))
    with tempfile.TemporaryDirectory() as tmp:
        holdout(Path(tmp).resolve())


if __name__ == "__main__":
    main()
