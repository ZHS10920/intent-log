"""Spec 003 pilot and interleaved C1/I1 comparison with local budget gates."""

import argparse
import asyncio
from datetime import date
from decimal import Decimal
import hashlib
import inspect
from pathlib import Path
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domains.d1_text import D1Text
from domains.d4_sim import D4Sim
from intentlog.acceptance import run_intent_first
from intentlog.budget import (BudgetLedger, BudgetedClient, Pricing,
                              estimate_intent_first_run_cost, estimate_item_judge_retry_cost,
                              require_budget)
from intentlog.classify import classify
from intentlog.coordinator import run_once
from intentlog.deepseek import DeepSeekClient
from intentlog.domain import BudgetError
from intentlog.log import EventLog


FIELDS = ("variant", "k", "repeat", "target_slots", "completed", "failed", "redundant",
          "redundant_per_target", "proposals", "rejected", "partial", "drift",
          "prompt_tokens", "completion_tokens", "unknown_usage_calls",
          "elapsed_s", "estimated_cny", "accounted_cny", "reserved_cny")


def _jobs(ks, repeats, pilot):
    if pilot:
        if len(ks) != 1 or repeats != 1:
            raise ValueError("pilot requires one k and one repeat")
        return [("I1", ks[0], 1)]
    jobs = []
    for k in ks:
        for repeat in range(1, repeats + 1):
            arms = ("C1", "I1") if repeat % 2 else ("I1", "C1")
            jobs.extend((arm, k, repeat) for arm in arms)
    return jobs


def _row(events, variant, k, repeat, n, elapsed, estimate, ledger, run_id):
    finish = events[-1]
    if finish["type"] != "run_finished":
        raise ValueError("cannot compare incomplete run")
    if variant == "C1":
        _, result = classify(events)
        completed = finish["payload"]["committed"]
        failed = finish["payload"]["failed"]
        redundant = result["redundant"]
        proposals = completed + failed
        rejected = partial = drift = 0
        unknown_usage_calls = None if failed else 0
    else:
        completed = finish["payload"]["completed"]
        failed = finish["payload"]["failed"]
        redundant = sum(max(len(group) - 1, 0) for group in
                        next(event for event in events if event["type"] == "judged")["payload"]["item_groups"])
        proposals = finish["payload"]["proposals"]
        rejected = finish["payload"]["rejected"]
        partial = len([event for event in events if event["type"] == "proposal_decided"
                       and event["payload"]["verdict"] == "partial"])
        drift = sum(next(event for event in events if event["type"] == "judged")["payload"]["drift_by_seq"].values())
        unknown_usage_calls = finish["payload"]["unknown_usage_calls"]
    usage = finish["payload"]["total_usage"]
    return {
        "variant": variant, "k": k, "repeat": repeat, "target_slots": n,
        "completed": completed, "failed": failed, "redundant": redundant,
        "redundant_per_target": "{:.3f}".format(redundant / n),
        "proposals": proposals, "rejected": rejected, "partial": partial, "drift": drift,
        "prompt_tokens": usage["prompt_tokens"], "completion_tokens": usage["completion_tokens"],
        "unknown_usage_calls": unknown_usage_calls,
        "elapsed_s": "{:.3f}".format(elapsed), "estimated_cny": str(estimate),
        "accounted_cny": str(ledger.spent_for(run_id)),
        "reserved_cny": str(ledger.reserved_for(run_id)),
    }


def run_grid(domain_factory, domain_name, n, ks, repeats, out, pilot=False,
             scan_budget=Decimal("90"), run_budget=Decimal("13"), max_attempts=3):
    """Preflight the whole approved grid before making requests or artifacts."""
    if n < 1 or not ks or any(k < 1 for k in ks) or repeats < 1:
        raise ValueError("invalid grid")
    jobs = _jobs(ks, repeats, pilot)
    probe = domain_factory(0, "probe", None)
    material = probe.load_material()
    if domain_name == "d1_text":
        text = probe.build_input(material, [], "C1")["material_text"]
        estimates = [
            probe.estimate_cost(n, material, variant="C1") +
            estimate_item_judge_retry_cost(n, pricing=probe.pricing) if arm == "C1" else
            estimate_intent_first_run_cost(text, n, pricing=probe.pricing, max_attempts=max_attempts)
            for arm, _, _ in jobs
        ]
        pricing = probe.pricing
    else:
        estimates = [Decimal("0") for _ in jobs]
        pricing = Pricing()
    require_budget(sum(estimates, Decimal("0")), scan_budget, estimates, run_budget)
    out = Path(out)
    names = ["{}-k{}-{}-r{}".format(domain_name, k, arm, repeat) for arm, k, repeat in jobs]
    if out.exists() and (any((out / (name + ".sqlite")).exists() for name in names)
                         or (out / "summary.md").exists()):
        raise FileExistsError("refusing to overwrite existing experiment")
    out.mkdir(parents=True, exist_ok=True)
    ledger = BudgetLedger(scan_budget, run_budget, pricing=pricing)
    rows = []
    for index, ((variant, k, repeat), estimate, run_id) in enumerate(zip(jobs, estimates, names)):
        domain = domain_factory(index, run_id, ledger)
        log = EventLog(str(out / (run_id + ".sqlite")))
        started = time.monotonic()
        try:
            if variant == "C1":
                events = asyncio.run(run_once(log, domain, run_id, n=n, k=k, variant="C1",
                                              budget_cny=run_budget))
            else:
                events = asyncio.run(run_intent_first(log, domain, run_id, n=n, k=k,
                                                      max_attempts=max_attempts, budget_cny=run_budget))
        except BaseException as error:
            (out / "interrupted.md").write_text(
                "# Incomplete spec 003 experiment\n\n- run_id: `{}`\n- error_type: `{}`\n"
                "- completed comparison rows: {}\n".format(run_id, type(error).__name__, len(rows)),
                encoding="utf-8",
            )
            raise
        finally:
            log.close()
        rows.append(_row(events, variant, k, repeat, n, time.monotonic() - started,
                         estimate, ledger, run_id))
    source_hash = hashlib.sha256(inspect.getsource(type(probe)).encode("utf-8")).hexdigest()
    lines = [
        "# Spec 003 {}".format("diagnostic pilot" if pilot else "C1/I1 comparison"), "",
        "- domain: `{}`".format(domain_name),
        "- material_id: `{}`".format(material.id),
        "- material_hash: `{}`".format(material.hash),
        "- domain_source_sha256: `{}`".format(source_hash),
        "- worker_model: `{}`".format(probe.worker_model),
        "- judge_model: `{}`".format(probe.judge_model),
        "- proposal_prompt_version: `{}`".format(getattr(probe, "proposal_prompt_version", "simulated")),
        "- arbiter_prompt_version: `{}`".format(getattr(probe, "arbiter_prompt_version", "simulated")),
        "- expansion_prompt_version: `{}`".format(getattr(probe, "expansion_prompt_version", "simulated")),
        "- item_judge_prompt_version: `{}`".format(probe.judge_prompt_version),
        "- drift_prompt_version: `{}`".format(getattr(probe, "drift_prompt_version", "simulated")),
        "- estimated_scan_cny: `{}`".format(sum(estimates, Decimal("0"))),
        "- local_scan_limit_cny: `{}`".format(scan_budget),
        "- local_run_limit_cny: `{}`".format(run_budget),
        "- actual_provider_bill: unavailable from token usage alone", "",
        "| " + " | ".join(FIELDS) + " |",
        "| " + " | ".join("---" for _ in FIELDS) + " |",
    ]
    lines.extend("| " + " | ".join(str(row[field]) for field in FIELDS) + " |" for row in rows)
    lines += ["", "Redundancy is reported per target slot together with completed slots; fewer items do not by themselves imply improvement."]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", choices=("d1", "d4"), default="d1")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--scan-budget-cny", type=Decimal)
    args = parser.parse_args(argv)
    pilot = args.pilot
    n, ks, repeats = (8, [4], 1) if pilot else (40, [1, 4, 40], 2)
    scan_budget, run_budget = (Decimal("2"), Decimal("2")) if pilot else (Decimal("90"), Decimal("13"))
    if args.scan_budget_cny is not None:
        if args.scan_budget_cny < 0 or args.scan_budget_cny > scan_budget:
            parser.error("scan budget override must be within the approved cap")
        scan_budget = args.scan_budget_cny
    out = args.out or Path("artifacts") / ("intent-{}-{}".format("pilot" if pilot else "grid", date.today()))
    if args.domain == "d1":
        pricing = Pricing()

        def factory(index, run_id, ledger):
            client = DeepSeekClient()
            if ledger is not None:
                client = BudgetedClient(client, ledger, run_id)
            return D1Text(client=client, pricing=pricing)

        domain_name = "d1_text"
    else:
        def factory(index, run_id, ledger):
            return D4Sim(m=40, p=0.8, q=0.1, seed=20261018 + index)

        domain_name = "d4_sim"
    try:
        rows = run_grid(factory, domain_name, n, ks, repeats, out, pilot=pilot,
                        scan_budget=scan_budget, run_budget=run_budget)
    except BudgetError as error:
        parser.exit(2, "budget gate refused: {}\n".format(error))
    print("completed {} runs; summary: {}".format(len(rows), out / "summary.md"))


if __name__ == "__main__":
    main()
