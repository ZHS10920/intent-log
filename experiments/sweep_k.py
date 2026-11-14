"""Run the approved k-sweep and write one SQLite log per run (AC-26)."""

import argparse
import asyncio
from datetime import date
from decimal import Decimal
import hashlib
import inspect
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domains.d1_text import D1Text
from domains.d4_sim import D4Sim
from intentlog.budget import Pricing, require_budget
from intentlog.classify import classify
from intentlog.coordinator import run_once
from intentlog.deepseek import DeepSeekClient
from intentlog.domain import BudgetError
from intentlog.log import EventLog


FIELDS = (
    "repeat", "n", "k", "variant", "committed", "failed", "redundant",
    "STALE", "SEEN_VIOLATED", "DRIFT", "UNSHARED",
    "intent_conflict_ratio", "key_collision_ratio", "judge_model", "judge_prompt_version",
)
DEFAULT_SCAN_BUDGET_CNY = Decimal("30")


def _sha_source(function):
    return hashlib.sha256(inspect.getsource(function).encode("utf-8")).hexdigest()


def run_sweep(domain_factory, domain_name, n, ks, variants, repeats, out,
              scan_budget=DEFAULT_SCAN_BUDGET_CNY, run_budget=Decimal("2")):
    """Preflight all cells before creating artifacts or making requests."""
    if n < 1 or repeats < 1 or not ks or not variants or any(k < 1 for k in ks):
        raise ValueError("invalid sweep grid")
    if any(variant not in ("C0", "C1") for variant in variants):
        raise ValueError("invalid variant")
    jobs = [(variant, k, repeat) for variant in variants for k in ks for repeat in range(1, repeats + 1)]
    probe = domain_factory(0)
    material = probe.load_material()
    estimates = [probe.estimate_cost(n, material, variant=variant) for variant, _, _ in jobs]
    require_budget(sum(estimates, Decimal("0")), scan_budget, estimates, run_budget)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for index, ((variant, k, repeat), estimate) in enumerate(zip(jobs, estimates)):
        domain = domain_factory(index)
        name = "{}-k{}-{}-r{}".format(domain_name, k, variant, repeat)
        path = out / (name + ".sqlite")
        if path.exists():
            raise FileExistsError("refusing to overwrite existing run log")
        log = EventLog(str(path))
        try:
            events = asyncio.run(run_once(log, domain, run_id=name, n=n, k=k, variant=variant,
                                          budget_cny=run_budget))
        finally:
            log.close()
        _, row = classify(events)
        row["repeat"] = repeat
        rows.append(row)
    source_url = getattr(probe, "material_metadata", None)
    source_url = source_url.get("source_url", "") if source_url else ""
    notes = [
        "# Spec 001 k sweep", "",
        "- domain: `{}`".format(domain_name),
        "- material_id: `{}`".format(material.id),
        "- material_hash: `{}`".format(material.hash),
        "- source_url: {}".format(source_url or "synthetic"),
        "- worker_model: `{}`".format(probe.worker_model),
        "- worker_prompt_version: `{}`".format(probe.worker_prompt_version),
        "- judge_model: `{}`".format(probe.judge_model),
        "- judge_prompt_version: `{}`".format(probe.judge_prompt_version),
        "- worker_prompt_source_sha256: `{}`".format(_sha_source(type(probe).generate)),
        "- item_judge_source_sha256: `{}`".format(_sha_source(type(probe).judge_items)),
        "- intent_judge_source_sha256: `{}`".format(_sha_source(type(probe).judge_intents)),
        "- estimated_scan_cost_cny: `{}`".format(sum(estimates, Decimal("0"))),
        "- actual_provider_bill: not available from token usage alone", "",
        "| " + " | ".join(FIELDS) + " |",
        "| " + " | ".join("---" for _ in FIELDS) + " |",
    ]
    for row in rows:
        notes.append("| " + " | ".join(str(row[field]) for field in FIELDS) + " |")
    (out / "summary.md").write_text("\n".join(notes) + "\n", encoding="utf-8")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", choices=("d1", "d4"), default="d1")
    parser.add_argument("--n", type=int, default=40)
    parser.add_argument("--k", default="1,2,4,8,40")
    parser.add_argument("--variants", default="C0,C1")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--budget-cny", type=Decimal, default=DEFAULT_SCAN_BUDGET_CNY)
    parser.add_argument("--run-budget-cny", type=Decimal, default=Decimal("2"))
    parser.add_argument("--usd-cny", type=Decimal, default=Decimal("8"))
    parser.add_argument("--out", type=Path, default=Path("artifacts") / ("sweep-" + date.today().isoformat()))
    parser.add_argument("--m", type=int, default=8, help="D4 topic count")
    parser.add_argument("--p", type=float, default=0.8, help="D4 compliance probability")
    parser.add_argument("--q", type=float, default=0.1, help="D4 drift probability")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args(argv)
    ks = [int(value) for value in args.k.split(",")]
    variants = args.variants.split(",")
    if args.domain == "d1":
        pricing = Pricing(usd_cny=args.usd_cny)
        factory = lambda index: D1Text(client=DeepSeekClient(), pricing=pricing)
        domain_name = "d1_text"
    else:
        factory = lambda index: D4Sim(m=args.m, p=args.p, q=args.q, seed=args.seed + index)
        domain_name = "d4_sim"
    try:
        rows = run_sweep(factory, domain_name, args.n, ks, variants, args.repeats, args.out,
                         scan_budget=args.budget_cny, run_budget=args.run_budget_cny)
    except BudgetError as error:
        parser.exit(2, "budget preflight refused: {}\n".format(error))
    print("completed {} runs; summary: {}".format(len(rows), args.out / "summary.md"))


if __name__ == "__main__":
    main()
