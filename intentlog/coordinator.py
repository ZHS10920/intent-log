"""Single-writer asyncio harness for the full-parallel arm (AC-02, AC-04–08)."""

import asyncio
import hashlib

from intentlog.domain import BudgetError, ParseError, ValidationError
from intentlog.log import canonical_json, project_intents


def _sum_usage(usage_dicts):
    total = {"prompt_tokens": 0, "completion_tokens": 0}
    for usage in usage_dicts:
        total["prompt_tokens"] += int(usage.get("prompt_tokens", 0))
        total["completion_tokens"] += int(usage.get("completion_tokens", 0))
    return total


async def run_once(log, domain, run_id, n, k, variant, worker_timeout_s=None, budget_cny=None):
    if n < 1 or k < 1 or variant not in ("C0", "C1"):
        raise ValueError("invalid run configuration")
    if log.latest_seq(run_id):
        raise ValueError("run_id already exists; interrupted runs use a new run_id")
    material = domain.load_material()
    log.append(run_id, "run_started", {
        "domain": domain.name,
        "material_id": material.id,
        "material_hash": material.hash,
        "n": n,
        "k": k,
        "variant": variant,
        "worker_model": domain.worker_model,
        "worker_prompt_version": domain.worker_prompt_version,
        "projection_version": "committed-intents-v1",
        "judge_model": domain.judge_model,
        "judge_prompt_version": domain.judge_prompt_version,
        "budget": str(budget_cny) if budget_cny is not None else None,
    })
    semaphore = asyncio.Semaphore(k)

    async def worker(index):
        async with semaphore:
            worker_id = str(index)
            based_on_seq = log.latest_seq(run_id)
            projection = project_intents(log.read(run_id), upto_seq=based_on_seq) if variant == "C1" else []
            worker_input = domain.build_input(material, projection, variant)
            projection_hash = hashlib.sha256(canonical_json(projection).encode("utf-8")).hexdigest()
            log.append(run_id, "worker_started", {
                "worker_id": worker_id,
                "based_on_seq": based_on_seq,
                "projection_hash": projection_hash,
            })
            try:
                if worker_timeout_s is None:
                    raw = await domain.generate(worker_input)
                else:
                    raw = await asyncio.wait_for(domain.generate(worker_input), timeout=worker_timeout_s)
                intent, item = domain.parse(raw)
                domain.validate(intent, item, material)
                log.append(run_id, "committed", {
                    "worker_id": worker_id,
                    "based_on_seq": based_on_seq,
                    "intent": intent,
                    "intent_key": domain.intent_key(intent),
                    "item": item,
                    "latency_s": raw.latency_s,
                    "usage": raw.usage,
                })
            except (ParseError, ValidationError, asyncio.TimeoutError, BudgetError) as exc:
                if isinstance(exc, ParseError):
                    reason = "parse_error"
                elif isinstance(exc, ValidationError):
                    reason = "validation_error"
                elif isinstance(exc, asyncio.TimeoutError):
                    reason = "timeout"
                else:
                    reason = "budget_refused"
                log.append(run_id, "worker_failed", {
                    "worker_id": worker_id,
                    "based_on_seq": based_on_seq,
                    "reason": reason,
                })

    await asyncio.gather(*(worker(index) for index in range(n)))
    commits = [event for event in log.read(run_id) if event["type"] == "committed"]
    items = [
        {"seq": event["seq"], "intent": event["payload"]["intent"], "item": event["payload"]["item"]}
        for event in commits
    ]
    item_result = await domain.judge_items(items)
    by_seq = {entry["seq"]: entry for entry in items}
    pairs = []
    for group in item_result["groups"]:
        members = sorted(group)
        if not members:
            continue
        for later_seq in members[1:]:
            pairs.append({
                "first_seq": members[0], "later_seq": later_seq,
                "first_intent": by_seq[members[0]]["intent"],
                "later_intent": by_seq[later_seq]["intent"],
            })
    intent_result = await domain.judge_intents(pairs)
    judge_usage = _sum_usage([item_result["usage"], intent_result["usage"]])
    log.append(run_id, "judged", {
        "item_groups_pass1": item_result["pass1"],
        "item_groups_pass2": item_result["pass2"],
        "item_groups": item_result["groups"],
        "intent_pairs": intent_result["pairs"],
        "judge_usage": judge_usage,
    })
    failed = len([event for event in log.read(run_id) if event["type"] == "worker_failed"])
    log.append(run_id, "run_finished", {
        "committed": len(commits),
        "failed": failed,
        "total_usage": _sum_usage([event["payload"]["usage"] for event in commits] + [judge_usage]),
        "estimated_cost": str(domain.estimate_cost(n, material, variant=variant)),
    })
    return log.read(run_id)
