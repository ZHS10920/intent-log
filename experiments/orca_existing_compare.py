"""014 T-05d. Independent counterfactuals, identical upstream unittest inventory."""

import json
import statistics
import time

from examples.orca_daily.call_rules import analyze
from examples.orca_daily.existing import (
    API,
    CALLER,
    CONSUMER,
    PROVIDER,
    Oracle,
    authorize_repair,
    replace,
    window,
)
from examples.orca_daily.project import digest, require

C_METHOD = """

    def test_consumption(self):
        items = iter(range(6))
        self.assertEqual(mi.nth(items, 2), 2)
        self.assertEqual(next(items), 3)
"""


def part(base, role):
    from examples.orca_daily.existing import WINDOWS

    path, lo, hi = WINDOWS[role]
    return "".join(base[path].splitlines(True)[lo - 1 : hi])


def candidates(base):
    api = (
        part(base, "A")
        .replace("take(n,", "take(count,")
        .replace("*n*", "*count*")
        .replace("iterable, n)", "iterable, count)")
    )
    spy = "    p, q = tee(iterable)\n    return take(n, q), p\n"
    return {
        "A": api,
        "B": spy,
        "F": spy.replace("take(n, q)", "take(n=n, iterable=q)"),
        "B2": spy.replace("take(n, q)", "take(count=n, iterable=q)"),
        "historical": part(base, "B").replace("head.copy()", "head"),
        "C": C_METHOD,
    }


def compare(path, archive):
    o = Oracle(path)
    o.preflight()
    base = o.base
    pieces = candidates(base)
    edits = {
        k: replace(base, "A" if k == "A" else "C" if k == "C" else "B", v)
        for k, v in pieces.items()
    }
    for k, v in edits.items():
        window(base, k if k in ("A", "C") else "B", v)
    upstream = {API: edits["A"]}
    pairs = {
        "base": {},
        "provider": upstream,
        "old_call": {CALLER: edits["F"]},
        "conflict": {**upstream, CALLER: edits["F"]},
        "compatible": {**upstream, CALLER: edits["B"]},
        "history": {CALLER: edits["historical"]},
        "fixed": {**upstream, CALLER: edits["B2"]},
        "upstream_bug": {
            API: base[API].replace("list(islice(iterable, n))", "list(islice(iterable, n or 1))", 1)
        },
    }
    direct = o.direct(PROVIDER, CONSUMER)
    chosen = sorted(o.related({PROVIDER, CONSUMER}))
    require(
        len([i for i in direct if ".SpyTests." in i]) == 5
        and len([i for i in chosen if ".TakeTests." in i]) == 4
        and not any(".NthTests." in i for i in chosen),
        "bad_edges",
    )
    report = dict(
        ids=digest(o.ids),
        edges=sorted(direct),
        selected=len(chosen),
        trace=o.usage[:2],
        covered=len(o.nodes),
        retests=o.retests,
        groups={},
        times=[],
    )
    for name, items in pairs.items():
        start = time.monotonic()
        static = analyze(base, {**base, **items}, {k: "A" if k == API else "B" for k in items})
        report["groups"][name] = dict(
            static_ms=round(1000 * (time.monotonic() - start), 1),
            static_rules=len(static["rules"]),
            static_alarms=sum(r["matrix"][-1] == "0" for r in static["rules"]),
            static_gaps=len(static["gaps"]),
            static_tests=len(static["tests"]),
        )
    results = {}
    for n in range(3):
        costs = {}
        for key in ["all", "subset"] if n % 2 == 0 else ["subset", "all"]:
            now = time.monotonic()
            for name, items in pairs.items():
                failed = o.check(items, chosen if key == "subset" else None)
                row = report["groups"][name]
                require(row.setdefault(key, sorted(failed)) == sorted(failed), "unstable_result")
                if key == "all":
                    results[name] = failed
            costs[key] = round(time.monotonic() - now, 4)
        report["times"].append(costs)
        print("comparison", n, costs, flush=True)
    report["misses"] = {
        k: sorted(set(v["all"]) - set(v["subset"])) for k, v in report["groups"].items()
    }
    report["median"] = {
        k: statistics.median(row[k] for row in report["times"]) for k in ("all", "subset")
    }
    report["invocations"] = len(o.usage)
    (archive / "comparison.json").write_text(json.dumps(report, indent=2))
    print(
        {k: len(v) for k, v in results.items()}, "selected", len(chosen), "rechecks", len(o.retests)
    )
    require(
        results["history"] == {"tests.test_more.SpyTests.test_immutable"}
        and not results["compatible"]
        and not results["fixed"]
        and results["upstream_bug"],
        "oracle",
    )
    authorize_repair(
        [results[k] for k in ("base", "old_call", "provider", "conflict")],
        direct,
        o.check(pairs["conflict"]),
    )
    return report
