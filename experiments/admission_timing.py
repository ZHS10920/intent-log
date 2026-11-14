"""005: bounded, offline D4 admission timing experiment, not a runtime API."""

import argparse
import asyncio
from collections import Counter
from dataclasses import asdict, dataclass
import hashlib
import itertools
import json
import math
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domains.d4_sim import D4Sim
from intentlog.domain import RawOutput, ValidationError
from intentlog.log import EventLog, canonical_json


PROTOCOL = "d4-admission-timing-v1"
ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Scenario:
    strategy: str
    plan: str
    behavior: str

    def validate(self):
        if (self.strategy not in ("O", "V", "S") or
                self.plan not in ("overlap", "sequential") or
                self.behavior not in ("compliant", "ignore", "disjoint")):
            raise ValueError("invalid admission timing scenario")
        if self.behavior == "disjoint" and (self.strategy, self.plan) != ("V", "overlap"):
            raise ValueError("disjoint control is only V/overlap")


def configurations():
    return [Scenario(strategy, plan, behavior)
            for plan in ("overlap", "sequential")
            for behavior in ("compliant", "ignore")
            for strategy in ("O", "V", "S")] + [Scenario("V", "overlap", "disjoint")]


class TimingD4(D4Sim):
    """Exact, deterministic worker; all admission policy stays in the experiment."""

    def __init__(self, behavior):
        super().__init__(m=2, p=1, q=0, seed=0)
        self.behavior = behavior

    async def propose(self, material, projection, worker_id, attempt, rejected):
        if self.behavior == "ignore":
            topic = 0
        elif self.behavior == "disjoint":
            topic = int(worker_id)
        else:
            occupied = {entry["intent"]["topic_id"] for entry in projection}
            topic = next((t for t in range(self.m) if t not in occupied), None)
        await asyncio.sleep(0)  # Scheduling yield, never a simulated latency measurement.
        return RawOutput({"intent": None if topic is None else {"topic_id": topic}},
                         {"prompt_tokens": 0, "completion_tokens": 0}, 0.0)


def project_decisions(events, upto_seq=None):
    """O observes commits; V/S observe accepted intents, including unfinished items."""
    return [{"seq": e["seq"], "intent": e["payload"]["intent"]}
            for e in events
            if (upto_seq is None or e["seq"] <= upto_seq)
            and (e["type"] == "observed_committed" or
                 (e["type"] == "candidate_decided" and e["payload"]["accepted"]))]


def _hash(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


async def run_case(log, run_id, scenario, domain=None, timeout_s=2.0):
    """Two slots with explicit readiness/snapshot/decision gates and bounded cleanup."""
    scenario.validate()
    if not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("timeout must be finite and positive")
    if log.latest_seq(run_id):
        raise ValueError("run_id exists; no recovery or overwrite")
    domain = domain if domain is not None else TimingD4(scenario.behavior)
    material = domain.load_material()
    log.append(run_id, "run_started", {
        "protocol": PROTOCOL, **asdict(scenario), "target": 2, "topics": 2,
        "max_attempts": 1 if scenario.strategy == "O" else 3,
        "domain": domain.name, "material_id": material.id, "material_hash": material.hash,
        "worker_model": "simulated", "external_cost_cny": 0,
    })
    all_ready, first_snapshot, both_snapshots = asyncio.Event(), asyncio.Event(), asyncio.Event()
    first_turn, first_decision = asyncio.Event(), asyncio.Event()
    arbiter_lock, serial_lock = asyncio.Lock(), asyncio.Lock()
    ready_count = snapshot_count = 0

    async def attempt_candidate(worker_id, attempt):
        nonlocal snapshot_count
        based_on_seq = log.latest_seq(run_id)
        visible = project_decisions(log.read(run_id), based_on_seq)
        log.append(run_id, "candidate_started", {
            "worker_id": worker_id, "attempt": attempt, "based_on_seq": based_on_seq,
            "projection_hash": _hash(visible),
        })
        if worker_id == "0" and attempt == 1:
            first_snapshot.set()
        if scenario.plan == "overlap" and scenario.strategy != "S" and attempt == 1:
            snapshot_count += 1
            if snapshot_count == 2:
                both_snapshots.set()
            await both_snapshots.wait()
        raw = await domain.propose(material, visible, worker_id, attempt, [])
        if raw.content["intent"] is None:
            log.append(run_id, "slot_failed", {
                "worker_id": worker_id, "reason": "no_candidate", "attempts": attempt,
            })
            if worker_id == "0":
                first_turn.set()
                first_decision.set()
            return None, None, True
        intent = domain.parse_proposal(raw)
        domain.validate_proposal(intent, material)
        candidate = log.append(run_id, "candidate_submitted", {
            "worker_id": worker_id, "attempt": attempt, "based_on_seq": based_on_seq,
            "projection_hash": _hash(visible), "intent": intent,
        })
        if worker_id == "1" and attempt == 1 and scenario.strategy != "S":
            await first_turn.wait()
        payload = {"worker_id": worker_id, "attempt": attempt, "candidate_seq": candidate["seq"],
                   "based_on_seq": based_on_seq, "intent": intent}
        if scenario.strategy == "O":
            origin = log.append(run_id, "observed_committed", payload)
            accepted = True  # Local branch only; no acceptance event or guarantee for O.
        else:
            async with arbiter_lock:
                considered_through_seq = log.latest_seq(run_id)
                current = project_decisions(log.read(run_id), considered_through_seq)
                if worker_id == "0" and attempt == 1:
                    first_turn.set()  # The other candidate may now contend for this lock.
                verdict = await domain.arbitrate(intent, current)
                matches = [entry["seq"] for entry in current if entry["intent"] == intent]
                if (verdict["matched_seqs"] != matches or
                        verdict["verdict"] != ("same" if matches else "different")):
                    raise ValidationError("D4 oracle disagrees with exact topic truth")
                accepted = not matches
                origin = log.append(run_id, "candidate_decided", {
                    **payload, "considered_through_seq": considered_through_seq,
                    "projection_hash": _hash(current), "matched_seqs": matches, "accepted": accepted,
                })
        if worker_id == "0" and attempt == 1:
            first_turn.set()
            first_decision.set()
        return intent, origin if accepted else None, False

    async def slot(worker_id):
        nonlocal ready_count
        ready_count += 1
        if ready_count == 2:
            all_ready.set()
        await all_ready.wait()  # Outside S's serial region: no barrier inside its lock.
        if worker_id == "1":
            await (first_decision if scenario.plan == "sequential" else first_snapshot).wait()
        for attempt in range(1, 2 if scenario.strategy == "O" else 4):
            if scenario.strategy == "S":
                async with serial_lock:
                    intent, origin, failed = await attempt_candidate(worker_id, attempt)
            else:
                intent, origin, failed = await attempt_candidate(worker_id, attempt)
            if failed:
                return
            if origin is None:
                continue
            log.append(run_id, "expansion_started", {"worker_id": worker_id, "origin_seq": origin["seq"]})
            raw = await domain.expand(material, intent, origin["seq"], worker_id)
            item = domain.parse_expansion(raw)
            domain.validate_expansion(intent, item, material)
            if item != intent:
                raise ValidationError("timing experiment requires faithful expansion")
            log.append(run_id, "item_completed", {
                "worker_id": worker_id, "origin_seq": origin["seq"], "intent": intent, "item": item,
                **({"accepted_seq": origin["seq"]} if scenario.strategy != "O" else {}),
            })
            return
        log.append(run_id, "slot_failed", {"worker_id": worker_id, "reason": "attempts_exhausted", "attempts": 3})

    tasks = [asyncio.create_task(slot(str(i))) for i in range(2)]
    group = asyncio.gather(*tasks)
    try:
        await asyncio.wait_for(group, timeout=timeout_s)
    except BaseException as error:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(group, return_exceptions=True)
        reason = ("cancelled" if isinstance(error, asyncio.CancelledError) else
                  "fixture_timeout" if isinstance(error, asyncio.TimeoutError) else "task_error")
        log.append(run_id, "run_interrupted", {"reason": reason})
        raise
    log.append(run_id, "run_finished", {"target": 2})
    return log.read(run_id)


def summarize(events):
    """Pure event projection; no model, clock, randomness, or 001 classification."""
    if (not events or events[-1]["type"] != "run_finished" or
            sum(e["type"] == "run_started" for e in events) != 1 or
            any(e["type"] == "run_interrupted" for e in events)):
        raise ValueError("cannot compare incomplete history")
    meta = events[0]["payload"]
    if meta.get("protocol") != PROTOCOL:
        raise ValueError("wrong history protocol")
    completed = [e for e in events if e["type"] == "item_completed"]
    failed = [e for e in events if e["type"] == "slot_failed"]
    terminal = completed + failed
    if len(terminal) != meta["target"] or len({e["payload"]["worker_id"] for e in terminal}) != meta["target"]:
        raise ValueError("slot terminal counts do not reconcile")
    candidates = [e for e in events if e["type"] == "candidate_submitted"]
    decisions = [e for e in events if e["type"] in ("candidate_decided", "observed_committed")]
    growth = []
    for e in decisions:
        p = e["payload"]
        considered = p.get("considered_through_seq", e["seq"] - 1)
        growth.append(sum(entry["seq"] > p["based_on_seq"]
                          for entry in project_decisions(events, considered)))
    topics = Counter(e["payload"]["item"]["topic_id"] for e in completed)
    return {
        "strategy": meta["strategy"], "plan": meta["plan"], "behavior": meta["behavior"],
        "control": meta["behavior"] == "disjoint", "target": meta["target"],
        "completed": len(completed), "failed": len(failed), "candidates": len(candidates),
        "rejected": sum(e["type"] == "candidate_decided" and not e["payload"]["accepted"] for e in decisions),
        "extra_attempts": sum(e["payload"]["attempt"] > 1 for e in candidates),
        "redundant": sum(size - 1 for size in topics.values()),
        "candidate_projection_grew": sum(count > 0 for count in growth),
        "added_decisions": sum(growth), "candidates_decided": len(decisions),
    }


def _normalized(events):
    return [{k: v for k, v in event.items() if k != "run_id"} for event in events]


def run_grid(out, scenarios=None):
    """Run only the approved 13 configurations twice, refusing existing output."""
    scenarios = list(configurations() if scenarios is None else scenarios)
    for scenario in scenarios:
        scenario.validate()
    if scenarios != configurations():
        raise ValueError("grid must match the approved 13 configurations")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    source_files = ["experiments/admission_timing.py", "domains/d4_sim/__init__.py",
                    "intentlog/log.py", "intentlog/domain.py"]
    config = {
        "protocol": PROTOCOL, "scenarios": [asdict(s) for s in scenarios], "repeats": 2,
        "slots": 2, "topics": 2, "external_cost_cny": 0, "model_calls": 0, "network_requests": 0,
        "source_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in source_files},
    }
    (out / "config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    rows, replay_hashes = [], []
    for scenario in scenarios:
        previous = None
        for repeat in (1, 2):
            name = "{}-{}-{}-r{}".format(scenario.strategy, scenario.plan, scenario.behavior, repeat)
            run_id = "{}:{}".format(out.resolve(), name)
            ticks = itertools.count()
            log = EventLog(out / (name + ".sqlite"), clock=lambda: float(next(ticks)))
            try:
                events = asyncio.run(run_case(log, run_id, scenario))
            finally:
                log.close()
            normalized = _normalized(events)
            row = summarize(events)
            if previous is not None and previous != (normalized, row):
                raise ValueError("deterministic replay mismatch; no success table written")
            previous = (normalized, row)
            replay_hashes.append({"run_id": run_id, "events_sha256": _hash(normalized)})
            rows.append({**row, "repeat": repeat, "run_id": run_id, "database": name + ".sqlite"})
    result = {"protocol": PROTOCOL, "replay_equal": True, "rows": rows, "replay_hashes": replay_hashes}
    (out / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    fields = ("strategy", "plan", "behavior", "repeat", "completed", "target", "failed", "candidates",
              "rejected", "extra_attempts", "redundant", "candidate_projection_grew", "added_decisions", "candidates_decided")
    lines = ["# Spec 005 controlled admission timing", "",
             "26 simulated runs; two identical replays per configuration. External cost: 0 CNY.", "",
             "Protocol validation only; not evidence of LLM effectiveness or real performance.", "",
             "O observes commits; V/S observe accepted intents. Growth counts decisions, not raw seq changes.",
             "Growth denominator: candidates_decided; redundancy is per completed topic group, not a success score.", ""]
    for control, title in ((False, "Main matrix"), (True, "Disjoint control")):
        lines.extend(["## " + title, "", "| " + " | ".join(fields) + " |",
                      "| " + " | ".join("---" for _ in fields) + " |"])
        lines.extend("| " + " | ".join(str(row[field]) for field in fields) + " |"
                     for row in rows if row["control"] == control)
        lines.append("")
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rows = run_grid(args.out)
    print("Completed {} simulated runs; deterministic replay matched; external cost 0 CNY.".format(len(rows)))


if __name__ == "__main__":
    main()
