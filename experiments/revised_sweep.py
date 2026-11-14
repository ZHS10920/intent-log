"""Spec 004 approved pilot and interleaved I1/I2 comparison with budget gates."""

import argparse
import asyncio
from datetime import date
from decimal import Decimal, ROUND_CEILING
import hashlib
import inspect
from pathlib import Path
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domains.d1_text import D1Text
from domains.d4_sim import D4Sim
from intentlog.acceptance import run_intent_first, run_intent_revised
from intentlog.budget import (BudgetLedger, BudgetedClient, Pricing,
                              estimate_intent_first_run_cost, estimate_revised_run_cost,
                              require_budget)
from intentlog.deepseek import DeepSeekClient
from intentlog.domain import BudgetError, RawOutput
from intentlog.log import EventLog


FIELDS = ("variant", "k", "repeat", "target_slots", "completed", "failed",
          "redundant", "redundant_per_target", "proposals", "revisions",
          "rejected", "partial", "drift", "prompt_tokens", "completion_tokens",
          "unknown_usage_calls", "elapsed_s", "estimated_cny", "accounted_cny",
          "reserved_cny")


def _jobs(pilot):
    return [("I2", 4, 1)] if pilot else [
        ("I1", 4, 1), ("I2", 4, 1), ("I2", 4, 2), ("I1", 4, 2),
    ]


def _final_prompt_uplift(probe, material, n):
    """Recheck actual D1 prompt shapes against the approved 300-token intent plan."""
    class Capture:
        def __init__(self):
            self.calls = []

        def complete(self, system, user, max_tokens):
            self.calls.append((system, user, max_tokens))
            if max_tokens == 200:
                content = '{"verdict":"different","matched_seqs":[]}'
            elif max_tokens == 300:
                content = '{"item":{"stem":"Q","answer":"A"}}'
            else:
                content = '{"intent":{"anchor":1,"question_type":"recall","target":"x"}}'
            return RawOutput(content, {"prompt_tokens": 0, "completion_tokens": 0}, 0.0)

    capture = Capture()
    domain = D1Text(client=capture, material_path=probe.material_path, pricing=probe.pricing)
    maximal_intent = {"anchor": 1, "question_type": "recall", "target": "x" * 750}
    accepted = [{"seq": seq, "intent": maximal_intent} for seq in range(1, n + 1)]
    rejected = [{"intent": maximal_intent, "reason": "same", "matched_seqs": [1]}] * 2
    asyncio.run(domain.propose(material, accepted, "0", 3, rejected))
    asyncio.run(domain.revise(material, accepted, maximal_intent, rejected, "0", 3, 999))
    asyncio.run(domain.arbitrate(maximal_intent, accepted))
    asyncio.run(domain.expand(material, maximal_intent, 999, "0"))

    def input_tokens(call):
        system, user, _ = call
        return int((Decimal(len(system) + len(user) + 1000) * Decimal("0.4"))
                   .to_integral_value(rounding=ROUND_CEILING))

    proposal, revision, arbitration, expansion = map(input_tokens, capture.calls)
    text = probe.build_input(material, [], "C1")["material_text"]
    base = int((Decimal(len(text) + 1000) * Decimal("0.4"))
               .to_integral_value(rounding=ROUND_CEILING))
    planned_proposal = base + n * 300 + 2 * 300
    planned_revision = planned_proposal + 1000
    planned_arbitration = 1000 + n * 300 + 150
    planned_expansion = base + 300
    shared = n * 3 * max(0, arbitration - planned_arbitration) + n * max(0, expansion - planned_expansion)
    extra_i1 = n * 3 * max(0, proposal - planned_proposal) + shared
    extra_i2 = (n * max(0, proposal - planned_proposal)
                + n * 2 * max(0, revision - planned_revision) + shared)
    per_input_token = (probe.pricing.input_usd_per_million * probe.pricing.usd_cny
                       / Decimal(1_000_000))
    return {"I1": Decimal(extra_i1) * per_input_token,
            "I2": Decimal(extra_i2) * per_input_token}


def _row(events, variant, k, repeat, n, elapsed, estimate, ledger, run_id):
    finish = events[-1]
    if finish["type"] != "run_finished":
        raise ValueError("cannot compare incomplete run")
    payload = finish["payload"]
    judged = next(event["payload"] for event in events if event["type"] == "judged")
    redundant = sum(max(len(group) - 1, 0) for group in judged["item_groups"])
    partial = sum(event["type"] == "proposal_decided" and
                  event["payload"]["verdict"] == "partial" for event in events)
    usage = payload["total_usage"]
    return {
        "variant": variant, "k": k, "repeat": repeat, "target_slots": n,
        "completed": payload["completed"], "failed": payload["failed"],
        "redundant": redundant, "redundant_per_target": "{:.3f}".format(redundant / n),
        "proposals": payload["proposals"], "revisions": payload.get("revisions", 0),
        "rejected": payload["rejected"], "partial": partial,
        "drift": sum(judged["drift_by_seq"].values()),
        "prompt_tokens": usage["prompt_tokens"], "completion_tokens": usage["completion_tokens"],
        "unknown_usage_calls": payload["unknown_usage_calls"],
        "elapsed_s": "{:.3f}".format(elapsed), "estimated_cny": str(estimate),
        "accounted_cny": str(ledger.spent_for(run_id)),
        "reserved_cny": str(ledger.reserved_for(run_id)),
    }


def run_grid(domain_factory, domain_name, out, pilot=False,
             scan_budget=Decimal("50"), run_budget=Decimal("13")):
    """Preflight every approved run before creating artifacts or making requests."""
    jobs = _jobs(pilot)
    n = 8 if pilot else 40
    probe = domain_factory(0, "probe", None)
    material = probe.load_material()
    if domain_name == "d1_text":
        text = probe.build_input(material, [], "C1")["material_text"]
        uplift = _final_prompt_uplift(probe, material, n)
        estimates = [
            (estimate_revised_run_cost(text, n, pricing=probe.pricing) if arm == "I2"
             else estimate_intent_first_run_cost(text, n, pricing=probe.pricing)) + uplift[arm]
            for arm, _, _ in jobs
        ]
        pricing = probe.pricing
    else:
        estimates = [Decimal("0") for _ in jobs]
        pricing = Pricing()
    require_budget(sum(estimates, Decimal("0")), scan_budget, estimates, run_budget)
    out = Path(out)
    names = ["{}-k{}-{}-r{}".format(domain_name, k, arm, repeat)
             for arm, k, repeat in jobs]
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
            runner = run_intent_revised if variant == "I2" else run_intent_first
            events = asyncio.run(runner(log, domain, run_id, n=n, k=k,
                                        budget_cny=run_budget))
        except BaseException as error:
            (out / "interrupted.md").write_text(
                "# Incomplete spec 004 experiment\n\n- run_id: `{}`\n- error_type: `{}`\n"
                "- completed comparison rows: {}\n".format(run_id, type(error).__name__, len(rows)),
                encoding="utf-8",
            )
            raise
        finally:
            log.close()
        rows.append(_row(events, variant, k, repeat, n, time.monotonic() - started,
                         estimate, ledger, run_id))
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()
    lines = [
        "# Spec 004 {}".format("I2 diagnostic pilot" if pilot else "I1/I2 comparison"), "",
        "- domain: `{}`".format(domain_name),
        "- material_id: `{}`".format(material.id),
        "- material_hash: `{}`".format(material.hash),
        "- domain_source_sha256: `{}`".format(hashlib.sha256(inspect.getsource(type(probe)).encode("utf-8")).hexdigest()),
        "- protocol_source_sha256: `{}`".format(digest(Path(__file__).parents[1] / "intentlog" / "acceptance.py")),
        "- harness_source_sha256: `{}`".format(digest(Path(__file__))),
        "- worker_model: `{}`".format(probe.worker_model),
        "- judge_model: `{}`".format(probe.judge_model),
        "- proposal_prompt_version: `{}`".format(getattr(probe, "proposal_prompt_version", "simulated")),
        "- reviser_prompt_version: `{}`".format(getattr(probe, "reviser_prompt_version", "simulated")),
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
    lines += ["", "Completion per target is the primary operational metric. Judge redundancy is descriptive pending human calibration."]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", choices=("d1", "d4"), default="d1")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--scan-budget-cny", type=Decimal)
    args = parser.parse_args(argv)
    scan_budget = Decimal("2") if args.pilot else Decimal("50")
    run_budget = Decimal("2") if args.pilot else Decimal("13")
    if args.scan_budget_cny is not None:
        if args.scan_budget_cny < 0 or args.scan_budget_cny > scan_budget:
            parser.error("scan budget override must be within the approved cap")
        scan_budget = args.scan_budget_cny
    out = args.out or Path("artifacts") / ("revision-{}-{}".format("pilot" if args.pilot else "grid", date.today()))
    if args.domain == "d1":
        pricing = Pricing()

        def factory(index, run_id, ledger):
            client = DeepSeekClient()
            if ledger is not None:
                client = BudgetedClient(client, ledger, run_id)
            return D1Text(client=client, pricing=pricing)

        name = "d1_text"
    else:
        def factory(index, run_id, ledger):
            return D4Sim(m=40, p=0.8, q=0.1, seed=20261103 + index)

        name = "d4_sim"
    try:
        rows = run_grid(factory, name, out, pilot=args.pilot,
                        scan_budget=scan_budget, run_budget=run_budget)
    except BudgetError as error:
        parser.exit(2, "budget gate refused: {}\n".format(error))
    print("completed {} runs; summary: {}".format(len(rows), out / "summary.md"))


if __name__ == "__main__":
    main()
