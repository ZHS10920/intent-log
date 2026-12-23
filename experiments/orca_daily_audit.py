"""T-04d. Read-only, offline recheck of the one pilot ledger and retained Git objects."""

import json
import sqlite3
from contextlib import closing

from examples.orca_daily.project import digest, read_files, sha
from examples.orca_daily.suite import ALL, PATHS, Suite, suite_hash
from examples.orca_daily.trial import BASE, git
from experiments.orca_daily_host import PATHS as TREES
from experiments.orca_daily_live import ARCHIVE, check_outcome
from experiments.orca_daily_tools import PARTS, SUITE
from experiments.orca_gateway import LIMIT, RESERVE, check, usage_cost


def reconcile(rows, run):
    totals = {r: dict(requests=0, input=0, cache=0, output=0, micro_cny=0) for r in "ABC"}
    pending = {}
    spent = 0
    for row in rows:
        p = row["payload"]
        check(p["run"] == run, "unrelated_charge")
        if row["type"] == "reserved":
            role = p["attempt"]
            check(
                role in totals and role not in pending.values() and p["micro_cny"] == RESERVE,
                "reservation",
            )
            pending[row["seq"]] = role
            totals[role]["requests"] += 1
            check(
                totals[role]["requests"] <= 6 and spent + len(pending) * RESERVE <= LIMIT,
                "over_budget",
            )
        else:
            check(row["type"] == "settled" and p["request"] in pending, "unmatched_charge")
            acc = totals[pending.pop(p["request"])]
            usage = p["usage"]
            cost = usage_cost(usage)
            check(cost == p["micro_cny"], "cost_mismatch")
            acc["micro_cny"] += cost
            acc["input"] += usage["input_tokens"] + usage.get("cache_creation_input_tokens", 0)
            acc["cache"] += usage.get("cache_read_input_tokens", 0)
            acc["output"] += usage["output_tokens"]
            spent += cost
    check(not pending and spent <= LIMIT, "unsettled")
    return totals


def stream(name, run):
    file = ARCHIVE / (name + ".sqlite")
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as db:
        check(db.execute("PRAGMA integrity_check").fetchone() == ("ok",), "database")
        rows = [
            dict(seq=n, type=t, payload=json.loads(p))
            for n, t, p in db.execute(
                "SELECT seq,type,payload FROM events WHERE run_id=? ORDER BY seq", (run,)
            )
        ]
        check(rows and all(e["seq"] == i for i, e in enumerate(rows, 1)), "sequence")
        return rows


def select(rows, name):
    return [e["payload"] for e in rows if e["type"] == name]


def verify_files(rows, audit):
    check(rows[0]["payload"]["suite"] == suite_hash() == SUITE, "suite")
    snapshots = {}
    for d in select(rows, "delivery_received"):
        role, attempt, oid = d["owner"], d["attempt"], d["commit"]
        path = TREES[role]
        parent = (
            next(x["commit"] for x in select(rows, "delivery_received") if x["attempt"] == "B")
            if attempt == "B2"
            else BASE
        )
        check(git(path, "rev-parse", oid + "^") == parent, "wrong_parent")
        names = PATHS[role]
        check(
            set(git(path, "diff", "--name-only", BASE, oid).splitlines()) == set(names),
            "changed_paths",
        )
        files = read_files(path, oid, names)
        check({k: sha(v.encode()) for k, v in files.items()} == d["files"], "blob")
        original = read_files(path, BASE, names)
        windows = {}
        for name, (key, start, end, expected) in zip(names, PARTS[role]):
            lines = original[name].splitlines(keepends=True)
            check(sha("".join(lines[start - 1 : end]).encode()) == expected, "baseline")
            left, right = "".join(lines[: start - 1]), "".join(lines[end:])
            check(files[name].startswith(left) and files[name].endswith(right), "outside_window")
            windows[key] = files[name][len(left) : len(files[name]) - len(right)]
        (entry,) = [p for p in select(audit, "committed") if p["attempt"] == attempt]
        check(entry["oid"] == oid and entry["windows"] == digest(windows), "candidate")
        snapshots[attempt] = files
    suite = Suite(dict(roles={"A": dict(path=TREES["A"])}, base=BASE, suite_hash=SUITE))
    suite.preflight()
    a, b, c, b2 = (snapshots[k] for k in ("A", "B", "C", "B2"))
    check(suite.check("B", b) == [] and suite.check("B", {**a, **b}) == ["caller.C1"], "cause")
    final = {**a, **b2, **c}
    check(suite.check("all", final) == [], "revalidation")
    tree = {**suite.base, **final}
    check(set(tree) == set(ALL), "inputs")
    probe = """import os,sys,unittest,io,json
sys.path.insert(0,os.getcwd())
from tests import test_budget
from unittest.mock import patch
calls=[]
original=test_budget.require_budget
def inspect(scan_estimate,scan_limit,run_estimates,run_limit):
    calls.append(scan_estimate==scan_limit and max(run_estimates)==run_limit)
    return original(scan_estimate,scan_limit,run_estimates,run_limit)
with patch.object(test_budget,'require_budget',inspect):
    suite=unittest.defaultTestLoader.loadTestsFromName('BudgetTests.test_exact_limit',test_budget)
    r=unittest.TextTestRunner(stream=io.StringIO()).run(suite)
print(json.dumps(r.wasSuccessful() and r.testsRun==1 and calls==[True]))
"""
    result = suite.sandbox.run(probe, tree)
    check(
        result["returncode"] == 0 and not result["reason"] and json.loads(result["stdout"]) is True,
        "budget_test",
    )


def main():
    (claim,) = stream("pilot", "pilot")
    run = claim["payload"]["run"]
    audit = stream("pilot", run)
    (bound,) = select(audit, "bound")
    coord = bound["run"]
    rows = stream(coord, coord)
    check_outcome(rows, audit)
    totals = reconcile(stream("pilot", "api"), run)
    (meter,) = select(audit, "meter")
    check(
        meter["held"] == 0 and sum(a["micro_cny"] for a in totals.values()) == meter["micro_cny"],
        "meter",
    )
    for role in totals:

        def by_role(kind, role=role):
            return [p for p in select(audit, kind) if p["role"] == role]

        (start,) = by_role("started")
        (end,) = by_role("verified")
        (terminal,) = by_role("terminal_created")
        check(
            terminal["terminal"] == start["terminal"]
            and all(start[k] == end[k] for k in ("pid", "session")),
            "continuity",
        )
        check(
            len(by_role("response")) == len(by_role("outbound")) == totals[role]["requests"],
            "request_count",
        )
    check(audit[-1]["type"] == "cleaned" and audit[-1]["payload"]["complete"], "cleanup")
    verify_files(rows, audit)
    print(
        json.dumps(
            dict(pilot=run, coord=coord, usage=totals, checks=6, deliveries=4, boundary=True)
        )
    )


if __name__ == "__main__":
    main()
