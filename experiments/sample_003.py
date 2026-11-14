"""Build the approved stratified, blind 003 calibration sample from finished logs."""

import argparse
from collections import Counter
from itertools import combinations
import json
from pathlib import Path
import random
import sqlite3


def _pairs(groups):
    return {tuple(sorted(pair)) for group in groups for pair in combinations(group, 2)}


def _text(item):
    return item.get("stem") or json.dumps(item, ensure_ascii=False, sort_keys=True)


def _answer(item):
    return item.get("answer") or "（模拟数据）"


def _candidates(path):
    conn = sqlite3.connect(str(path))
    try:
        events = [(seq, kind, json.loads(payload)) for seq, kind, payload in
                  conn.execute("SELECT seq, type, payload FROM events ORDER BY seq")]
    finally:
        conn.close()
    if not events or events[-1][1] != "run_finished":
        return []
    protocol = events[0][2].get("protocol")
    variant = "I2" if protocol == "intent-revised-v1" else ("I1" if protocol == "intent-first-v1" else "C1")
    decisions = {seq: payload for seq, kind, payload in events if kind == "proposal_decided"
                 and payload["accepted"]}
    item_events = [(seq, payload) for seq, kind, payload in events
                   if kind == ("item_completed" if variant in ("I1", "I2") else "committed")]
    items = {seq: payload["item"] for seq, payload in item_events}
    keys = {seq: (decisions[payload["accepted_seq"]]["intent_key"] if variant in ("I1", "I2")
                  else payload["intent_key"]) for seq, payload in item_events}
    accepted_to_item = {payload["accepted_seq"]: seq for seq, payload in item_events} if variant in ("I1", "I2") else {}
    partial_pairs = set()
    if variant in ("I1", "I2"):
        for seq, kind, payload in events:
            if kind == "proposal_decided" and payload["accepted"] and payload["verdict"] == "partial":
                for earlier in payload["matched_seqs"]:
                    if earlier in accepted_to_item and seq in accepted_to_item:
                        partial_pairs.add(tuple(sorted((accepted_to_item[earlier], accepted_to_item[seq]))))
    judged = next(payload for _, kind, payload in events if kind == "judged")
    first = _pairs(judged["item_groups_pass1"])
    second = _pairs(judged["item_groups_pass2"])
    final = _pairs(judged["item_groups"])
    result = []
    for a, b in combinations(sorted(items), 2):
        pair = (a, b)
        result.append({
            "variant": variant, "run_id": path.stem, "first_seq": a, "later_seq": b,
            "first_item": items[a], "later_item": items[b],
            "judge_same": pair in final,
            "pass_disagreement": (pair in first) != (pair in second),
            "key_collision": keys[a] == keys[b],
            "partial_boundary": pair in partial_pairs,
        })
    return result


def build_blind_sample(grid, per_arm=15, seed=20261018):
    if per_arm < 1:
        raise ValueError("per_arm must be positive")
    grid = Path(grid)
    candidates = [row for path in sorted(grid.glob("*.sqlite")) for row in _candidates(path)]
    rng = random.Random(seed)

    def choose(rows, count):
        rows = list(rows)
        rng.shuffle(rows)
        rows.sort(key=lambda row: (row["partial_boundary"], row["pass_disagreement"],
                                   row["key_collision"] and not row["judge_same"]), reverse=True)
        return rows[:count]

    selected = []
    for variant in ("C1", "I1"):
        arm = [row for row in candidates if row["variant"] == variant]
        positives = [row for row in arm if row["judge_same"]]
        negatives = [row for row in arm if not row["judge_same"]]
        chosen = choose(positives, (per_arm + 1) // 2) + choose(negatives, per_arm // 2)
        used = {(row["run_id"], row["first_seq"], row["later_seq"]) for row in chosen}
        chosen += choose((row for row in arm if
                          (row["run_id"], row["first_seq"], row["later_seq"]) not in used),
                         per_arm - len(chosen))
        selected.extend(chosen)
    rng.shuffle(selected)
    blind = ["# 003 题目对盲评", "",
             "只根据题干、答案和原文，将每对标为 `同一`、`部分重合`、`不同` 或 `不确定`。",
             "不要推断实验组或参考模型预测；不确定请写原因。该分层样本不能估计总体准确率。", "",
             "| 编号 | 人工判断 | 备注 |", "|---|---|---|"]
    key = []
    for index, row in enumerate(selected, 1):
        pair_id = "P{:02d}".format(index)
        blind.append("| {} |  |  |".format(pair_id))
        key.append({name: row[name] for name in
                    ("variant", "run_id", "first_seq", "later_seq", "judge_same",
                     "pass_disagreement", "key_collision", "partial_boundary")})
        key[-1]["pair_id"] = pair_id
    for index, row in enumerate(selected, 1):
        blind += ["", "## P{:02d}".format(index), "",
                  "**题 A：** {}".format(_text(row["first_item"])), "",
                  "**答案 A：** {}".format(_answer(row["first_item"])), "",
                  "**题 B：** {}".format(_text(row["later_item"])), "",
                  "**答案 B：** {}".format(_answer(row["later_item"]))]
    return "\n".join(blind) + "\n", key


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("grid", type=Path)
    args = parser.parse_args(argv)
    blind, key = build_blind_sample(args.grid)
    if not key:
        parser.error("no completed runs with item pairs")
    blind_path = args.grid / "calibration-30.md"
    key_path = args.grid / "calibration-30-key.json"
    if blind_path.exists() or key_path.exists():
        parser.error("refusing to overwrite calibration sample")
    blind_path.write_text(blind, encoding="utf-8")
    key_path.write_text(json.dumps(key, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    counts = Counter(row["variant"] for row in key)
    print("sampled {} pairs: {}".format(len(key), dict(counts)))


if __name__ == "__main__":
    main()
