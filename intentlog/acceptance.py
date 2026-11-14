"""Single-writer intent acceptance and spec 004 bounded revision."""

import asyncio
import hashlib

from intentlog.domain import BudgetError, ParseError, ValidationError
from intentlog.log import canonical_json


def project_accepted_intents(events, upto_seq=None):
    """Project accepted decisions, including intents whose items are unfinished."""
    return [
        {"seq": event["seq"], "intent": event["payload"]["intent"]}
        for event in events
        if event["type"] == "proposal_decided"
        and event["payload"]["accepted"]
        and (upto_seq is None or event["seq"] <= upto_seq)
    ]


def _hash(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _usage(events):
    total = {"prompt_tokens": 0, "completion_tokens": 0}
    for event in events:
        usage = event["payload"].get("usage") or event["payload"].get("judge_usage")
        if usage:
            for key in total:
                total[key] += int(usage.get(key, 0))
    return total


def _reason(error):
    if isinstance(error, ParseError):
        return "parse_error"
    if isinstance(error, ValidationError):
        return "validation_error"
    if isinstance(error, asyncio.TimeoutError):
        return "timeout"
    if isinstance(error, BudgetError):
        return "budget_refused"
    return "model_error"


async def run_intent_first(log, domain, run_id, n, k, max_attempts=3,
                           worker_timeout_s=None, budget_cny=None):
    """Run one approved intent-first arm; no implicit repair or state table."""
    return await _run_intent_protocol(log, domain, run_id, n, k, max_attempts,
                                      worker_timeout_s, budget_cny, revised=False)


async def run_intent_revised(log, domain, run_id, n, k, max_attempts=3,
                             worker_timeout_s=None, budget_cny=None):
    """Run spec 004: one worker proposal, then at most two coordinator revisions."""
    return await _run_intent_protocol(log, domain, run_id, n, k, max_attempts,
                                      worker_timeout_s, budget_cny, revised=True)


async def _run_intent_protocol(log, domain, run_id, n, k, max_attempts,
                               worker_timeout_s, budget_cny, revised):
    if n < 1 or k < 1 or max_attempts < 1:
        raise ValueError("invalid run configuration")
    if log.latest_seq(run_id):
        raise ValueError("run_id already exists; interrupted runs use a new run_id")
    material = domain.load_material()
    log.append(run_id, "run_started", {
        "protocol": "intent-revised-v1" if revised else "intent-first-v1", "domain": domain.name,
        "material_id": material.id, "material_hash": material.hash,
        "n": n, "k": k, "max_attempts": max_attempts,
        "worker_model": domain.worker_model, "judge_model": domain.judge_model,
        "proposal_prompt_version": getattr(domain, "proposal_prompt_version", "simulated"),
        **({"reviser_prompt_version": getattr(domain, "reviser_prompt_version", "simulated")}
           if revised else {}),
        "arbiter_prompt_version": getattr(domain, "arbiter_prompt_version", "simulated"),
        "expansion_prompt_version": getattr(domain, "expansion_prompt_version", "simulated"),
        "judge_prompt_version": domain.judge_prompt_version,
        "drift_prompt_version": getattr(domain, "drift_prompt_version", "simulated"),
        "budget": str(budget_cny) if budget_cny is not None else None,
    })
    worker_slots = asyncio.Semaphore(k)
    arbiter_lock = asyncio.Lock()
    revision_lock = asyncio.Lock()

    async def call(method, *args):
        if worker_timeout_s is None:
            return await method(*args)
        return await asyncio.wait_for(method(*args), timeout=worker_timeout_s)

    async def slot(index):
        worker_id = str(index)
        rejected = []
        original_intent = None
        original_proposal_seq = None
        for attempt in range(1, max_attempts + 1):
            raw = None
            is_revision = revised and attempt > 1
            stage = "revision" if is_revision else "proposal"
            async with (revision_lock if is_revision else worker_slots):
                based_on_seq = log.latest_seq(run_id)
                projection = project_accepted_intents(log.read(run_id), upto_seq=based_on_seq)
                projection_hash = _hash(projection)
                stage_payload = {
                    "worker_id": worker_id, "attempt": attempt,
                    "based_on_seq": based_on_seq, "projection_hash": projection_hash,
                    "rejected_history_hash": _hash(rejected),
                }
                if is_revision:
                    stage_payload["original_proposal_seq"] = original_proposal_seq
                log.append(run_id, stage + "_started", stage_payload)
                try:
                    if is_revision:
                        raw = await call(domain.revise, material, projection, original_intent,
                                         rejected, worker_id, attempt, based_on_seq)
                    else:
                        raw = await call(domain.propose, material, projection, worker_id, attempt, rejected)
                    intent = domain.parse_proposal(raw)
                    domain.validate_proposal(intent, material)
                except (ParseError, ValidationError, asyncio.TimeoutError, BudgetError, RuntimeError) as error:
                    failed_payload = {
                        "worker_id": worker_id, "attempt": attempt,
                        "based_on_seq": based_on_seq, "reason": _reason(error),
                        "usage": raw.usage if raw is not None else getattr(error, "usage", None),
                    }
                    if is_revision:
                        failed_payload["original_proposal_seq"] = original_proposal_seq
                    log.append(run_id, stage + "_failed", failed_payload)
                    if isinstance(error, (ParseError, ValidationError)):
                        if revised and not is_revision:
                            log.append(run_id, "slot_failed", {
                                "worker_id": worker_id, "reason": "invalid_initial_proposal", "attempts": 1,
                            })
                            return
                        continue
                    raise
            submitted_payload = {
                "worker_id": worker_id, "attempt": attempt,
                "based_on_seq": based_on_seq, "projection_hash": projection_hash,
                "rejected_history_hash": _hash(rejected),
                "intent": intent, "intent_key": domain.intent_key(intent),
                "usage": raw.usage, "latency_s": raw.latency_s,
            }
            if is_revision:
                submitted_payload["original_proposal_seq"] = original_proposal_seq
            submitted_event = log.append(run_id, stage + "_submitted", submitted_payload)
            if revised and not is_revision:
                original_intent = intent
                original_proposal_seq = submitted_event["seq"]
            async with arbiter_lock:
                considered_through_seq = log.latest_seq(run_id)
                accepted = project_accepted_intents(log.read(run_id), upto_seq=considered_through_seq)
                try:
                    decision = await call(domain.arbitrate, intent, accepted)
                    verdict = decision["verdict"]
                    matches = decision["matched_seqs"]
                    if verdict not in ("same", "partial", "different") or not isinstance(matches, list):
                        raise ValidationError("invalid arbiter verdict")
                    allowed = {entry["seq"] for entry in accepted}
                    if any(type(seq) is not int or seq not in allowed for seq in matches):
                        raise ValidationError("invalid arbiter match")
                except (ValidationError, asyncio.TimeoutError, BudgetError, RuntimeError, KeyError) as error:
                    log.append(run_id, "arbitration_failed", {
                        "worker_id": worker_id, "attempt": attempt,
                        "considered_through_seq": considered_through_seq,
                        "reason": _reason(error),
                        "usage": getattr(error, "usage", None),
                    })
                    raise
                accepted_here = verdict != "same"
                decision_payload = {
                    "worker_id": worker_id, "attempt": attempt,
                    "intent": intent, "intent_key": domain.intent_key(intent),
                    "based_on_seq": based_on_seq,
                    "considered_through_seq": considered_through_seq,
                    "projection_hash": _hash(accepted),
                    "verdict": verdict, "matched_seqs": matches,
                    "accepted": accepted_here, "usage": decision["usage"],
                }
                if revised:
                    decision_payload["source"] = stage
                decision_event = log.append(run_id, "proposal_decided", decision_payload)
            if not accepted_here:
                rejected.append({"intent": intent, "reason": verdict, "matched_seqs": matches})
                continue
            accepted_seq = decision_event["seq"]
            raw = None
            async with worker_slots:
                log.append(run_id, "expansion_started", {
                    "worker_id": worker_id, "accepted_seq": accepted_seq,
                })
                try:
                    raw = await call(domain.expand, material, intent, accepted_seq, worker_id)
                    item = domain.parse_expansion(raw)
                    domain.validate_expansion(intent, item, material)
                except (ParseError, ValidationError, asyncio.TimeoutError, BudgetError, RuntimeError) as error:
                    log.append(run_id, "expansion_failed", {
                        "worker_id": worker_id, "accepted_seq": accepted_seq,
                        "reason": _reason(error),
                        "usage": raw.usage if raw is not None else getattr(error, "usage", None),
                    })
                    if isinstance(error, BudgetError):
                        raise
                    return
            log.append(run_id, "item_completed", {
                "worker_id": worker_id, "accepted_seq": accepted_seq,
                "intent": intent, "item": item,
                "usage": raw.usage, "latency_s": raw.latency_s,
            })
            return
        log.append(run_id, "slot_failed", {
            "worker_id": worker_id, "reason": "attempts_exhausted",
            "attempts": max_attempts,
        })

    tasks = [asyncio.create_task(slot(index)) for index in range(n)]
    try:
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        completed = [event for event in log.read(run_id) if event["type"] == "item_completed"]
        items = [
            {"seq": event["seq"], "intent": event["payload"]["intent"],
             "item": event["payload"]["item"]}
            for event in completed
        ]
        item_result = await domain.judge_items(items)
        by_seq = {entry["seq"]: entry for entry in items}
        pairs = []
        for group in item_result["groups"]:
            members = sorted(group)
            for later_seq in members[1:]:
                pairs.append({
                    "first_seq": members[0], "later_seq": later_seq,
                    "first_intent": by_seq[members[0]]["intent"],
                    "later_intent": by_seq[later_seq]["intent"],
                })
        intent_result = await domain.judge_intents(pairs)
        drift_result = await domain.judge_drift(items)
        judge_usage = {
            key: sum(int(result["usage"].get(key, 0)) for result in
                     (item_result, intent_result, drift_result))
            for key in ("prompt_tokens", "completion_tokens")
        }
        log.append(run_id, "judged", {
            "item_groups_pass1": item_result["pass1"],
            "item_groups_pass2": item_result["pass2"],
            "item_groups": item_result["groups"],
            "intent_pairs": intent_result["pairs"],
            "drift_by_seq": drift_result["by_seq"],
            "judge_usage": judge_usage,
        })
        events = log.read(run_id)
        failed = len([event for event in events if event["type"] in ("slot_failed", "expansion_failed")])
        unknown_usage = len([event for event in events if event["type"] in
                             ("proposal_failed", "revision_failed", "expansion_failed")
                             and event["payload"].get("usage") is None])
        finish_payload = {
            "completed": len(completed), "failed": failed,
            "proposals": len([event for event in events if event["type"] == "proposal_submitted"]),
            "rejected": len([event for event in events if event["type"] == "proposal_decided"
                             and not event["payload"]["accepted"]]),
            "unknown_usage_calls": unknown_usage,
            "total_usage": _usage(events),
        }
        if revised:
            finish_payload["revisions"] = len([event for event in events if event["type"] == "revision_submitted"])
        log.append(run_id, "run_finished", finish_payload)
    except BaseException as error:
        log.append(run_id, "run_interrupted", {"reason": _reason(error)})
        raise
    return log.read(run_id)
