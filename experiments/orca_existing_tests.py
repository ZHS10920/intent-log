"""Spec 014 T-05. The only networked acquisition is a fixed public Git revision."""

import asyncio
import fcntl
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from examples.orca_daily.existing import BLOBS, pinned
from examples.orca_daily.project import digest, read_files, sha
from examples.orca_daily.trial import ROOT, git
from experiments.orca_existing_agents import ExistingBudget, ExistingRound, Local, mock
from experiments.orca_gateway import LIMIT, RESERVE, Refused, check
from intentlog.log import EventLog

ARCHIVE = ROOT / "artifacts/orca-014"
PROJECT = ARCHIVE / "more-itertools"
BASE = "41a6d0fcc01b29e6c5839979a16a834a7b4d0fd8"
PREVIOUS = "38028a626c44c469d71d897e7f4b08b01065f23481b8d3bcaa9bc4f15d330746"
RETEST_LIMIT = 20_000_000 - 10_696 - RESERVE
PREVIOUS_V03 = "89eee31a8da5eb37fe8690f61df4a2fbdc575d697660775065209dcf58db5ebd"
LIVE_LIMIT = RETEST_LIMIT - 6_376 - 2 * RESERVE
PREVIOUS_V04 = "511084ac4eafaba69967ea651c12e0a3c35116dcea01edd04c41a9b86b90dca1"
PILOT_LIMIT = LIVE_LIMIT - 13_936


def verify_previous(path, expected=PREVIOUS):
    """Match both receipts and unresolved holds from a frozen attempt."""
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT seq,type,payload FROM events WHERE run_id='api' ORDER BY seq"
        ).fetchall()
        check(digest(rows) == expected and LIMIT == 20_000_000 and RESERVE == 5_242_880,
              "prior_ledger_changed")
    finally:
        db.close()


def verify_carry(archive):
    verify_previous(archive / "pilot.sqlite")
    verify_previous(archive / "pilot-v03.sqlite", PREVIOUS_V03)
    verify_previous(archive / "pilot-v04.sqlite", PREVIOUS_V04)


def fetch():
    os.umask(0o077)
    PROJECT.mkdir(parents=True, exist_ok=True)
    if PROJECT.resolve() != PROJECT:
        raise ValueError("path")
    if not (PROJECT / ".git").exists():
        git(PROJECT, "init", "-q", "-b", "codex/il014-base")
    if git(PROJECT, "remote"):
        raise ValueError("remote")
    if not git(PROJECT, "rev-list", "--all"):
        subprocess.run(
            [
                "/usr/bin/git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "credential.helper=",
                "-c",
                "http.followRedirects=false",
                "fetch",
                "--no-tags",
                "--no-recurse-submodules",
                "--depth=1",
                "https://github.com/more-itertools/more-itertools.git",
                BASE,
            ],
            env=dict(
                PATH="/usr/bin:/bin",
                GIT_CONFIG_NOSYSTEM="1",
                GIT_CONFIG_GLOBAL="/dev/null",
                GIT_ALLOW_PROTOCOL="https",
                GIT_TERMINAL_PROMPT="0",
            ),
            cwd=PROJECT,
            timeout=100,
            check=True,
        )
        git(PROJECT, "update-ref", "refs/heads/codex/il014-base", BASE)
    print(git(PROJECT, "rev-parse", "HEAD"))


def verify():
    check(
        git(PROJECT, "rev-parse", "HEAD") == BASE
        and not git(PROJECT, "remote")
        and git(PROJECT, "rev-parse", BASE + ":LICENSE")
        == "0a523bece3e50519653c4d7a38399baa487fefa1",
        "revision",
    )
    return pinned(read_files(PROJECT, BASE, BLOBS))


async def exercise(mode, log, live=False):
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="il14-") as tmp:
        lab = Path(tmp)
        if live:
            from experiments.orca_existing_host import ExistingHost
            from experiments.orca_gateway import deepseek

            host = ExistingHost(lab, PROJECT, mode)
            send = deepseek(os.environ["DEEPSEEK_API_KEY"])
        else:
            host = Local(lab / "sample", PROJECT)
            send = mock(mode, verify())
        trial = ExistingRound(host, lab, log, send, live, mode="F" if mode == "F2" else mode,
                              limit=PILOT_LIMIT)
        if mode == "F2":
            trial.ledger = "pilot-F2"
        print(mode, trial.id, flush=True)
        try:
            await asyncio.wait_for(trial.execute(), 600)
        finally:
            try:
                await trial.finish()
            finally:
                if getattr(host, "run", None):
                    src = host.home / (host.run + ".sqlite")
                    if src.exists():
                        shutil.copyfile(src, ARCHIVE / src.name)
                    report = host.home / (host.run + ".checks.json")
                    if report.exists():
                        shutil.copyfile(report, ARCHIVE / report.name)
                for role, peer in trial.peers.items():
                    if peer.errors:
                        print("peer", role, peer.errors)
        return trial.repaired


def version():
    from examples.orca_daily.existing import suite_hash

    paths = [
        p
        for pat in (
            "experiments/orca*.py",
            "examples/orca_daily/*.py",
            "plugins/orca/*.mjs",
            "plugins/orca/*.tsx",
            "intentlog/*.py",
            "bin/intent-log",
        )
        for p in sorted(ROOT.glob(pat))
    ]
    return digest([suite_hash(), [(str(p.relative_to(ROOT)), sha(p.read_bytes())) for p in paths]])


def approve_offline(record):
    check(
        record.get("version") == version()
        and record.get("rounds") == {"N": None, "S": "own_defect",
                                     "E": "combination_only", "F": "combination_only"}
        and record.get("compared") is True
        and record.get("stable") is True,
        "preflight_pending",
    )


def check_recheck(log, host):
    check(not log.read("pilot-F2"), "already_claimed")
    for mode in "NF":
        claims = log.read("pilot-" + mode)
        check(len(claims) == 1 and claims[0]["type"] == "claimed", "prior_claim")
        rows = log.read(claims[0]["payload"]["run"])
        check(rows and rows[-1]["type"] == "cleaned"
              and rows[-1]["payload"]["complete"] == (mode == "N"), "prior_cleanup")
        starts = [e["payload"] for e in rows if e["type"] == "existing"]
        check([(s["pid"], s["runtime"]) for s in starts] == [host], "host_changed")
        results = [e["payload"]["status"] for e in rows if e["type"] == "host_result"]
        check(results == (["complete"] if mode == "N" else ["interrupted"]), "prior_result")
        if mode == "N":
            check([e["payload"]["repaired"] for e in rows if e["type"] == "validated"]
                  == [False], "prior_repair")


async def pilot(record, recheck=False):
    from experiments.orca_daily_host import META, identity

    approve_offline(record)
    check(META.is_file(), "no_running_orca")
    host = identity()
    check(os.environ.get("DEEPSEEK_API_KEY"), "missing_key")
    log = EventLog(ARCHIVE / "pilot-v05.sqlite")
    try:
        if recheck:
            check_recheck(log, host)
        else:
            check(not log.read("pilot-N") and not log.read("pilot-F"), "already_claimed")
        for mode in (["F2"] if recheck else ["N", "F"]):
            approve_offline(record)
            check(identity() == host, "host_changed")
            verify_carry(ARCHIVE)
            budget = ExistingBudget(log, "preflight", limit=PILOT_LIMIT)
            check(budget.spent + budget.reservation <= PILOT_LIMIT, "budget")
            log.append("carry", "prior_checked", dict(
                mode=mode, digests=[PREVIOUS, PREVIOUS_V03, PREVIOUS_V04], prior_settled=31_008,
                prior_held=3 * RESERVE, limit=PILOT_LIMIT, reservation=budget.reservation,
            ))
            repaired = await exercise(mode, log, True)
            if repaired == "combination_only":
                break
    finally:
        log.close()


async def main(action, recheck=False):
    os.umask(0o077)
    if action != "pilot":
        os.environ.pop("DEEPSEEK_API_KEY", None)
    if action == "fetch":
        fetch()
        verify()
        return
    verify()
    with (ARCHIVE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "offline":
            from examples.orca_daily.existing import Oracle
            from experiments.orca_existing_compare import compare

            stamp = version()
            baseline = Oracle(PROJECT)
            baseline.sandbox.selfcheck()
            for i in range(22):
                check(not baseline.check(trace=not i % 2), "unstable_baseline")
            (ARCHIVE / "stability.json").write_text(
                json.dumps(dict(usage=baseline.usage, retests=baseline.retests))
            )
            print("stable", len(baseline.usage), flush=True)
            comparison = compare(PROJECT, ARCHIVE)
            check(not any(comparison["misses"].values()), "selection_missed")
            rounds = {}
            log = EventLog(ARCHIVE / "mock.sqlite")
            try:
                for mode in "NSEF":
                    rounds[mode] = await exercise(mode, log)
            finally:
                log.close()
            record = dict(version=stamp, rounds=rounds, stable=True, compared=True)
            approve_offline(record)
            (ARCHIVE / "offline.json").write_text(json.dumps(record))
            print("offline complete", rounds)
        elif action == "pilot":
            await pilot(json.loads((ARCHIVE / "offline.json").read_text()), recheck)


if __name__ == "__main__":
    if sys.argv[1:] not in (["fetch"], ["offline"], ["pilot"], ["pilot", "--recheck-f"]):
        raise SystemExit("fetch | offline | pilot [--recheck-f]")
    try:
        asyncio.run(main(sys.argv[1], len(sys.argv) == 3))
    except Exception as e:
        import traceback

        print(
            [(Path(s.filename).name, s.lineno) for s in traceback.extract_tb(e.__traceback__)[-8:]]
        )
        raise SystemExit(str(e) if isinstance(e, Refused) else type(e).__name__) from None
