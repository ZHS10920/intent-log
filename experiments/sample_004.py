"""Build the spec 004 fixed-seed blind sample from completed I1/I2 logs."""

import argparse
from collections import Counter
import json
from pathlib import Path
import random
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.sample_003 import _answer, _candidates, _text


def build_blind_sample(grid, per_arm=15, seed=20261103):
    if per_arm < 1:
        raise ValueError("per_arm must be positive")
    grid = Path(grid)
    candidates = [row for path in sorted(grid.glob("*.sqlite")) for row in _candidates(path)]
    rng = random.Random(seed)
    selected = []
    for variant in ("I1", "I2"):
        for repeat, quota in ((1, per_arm // 2), (2, per_arm - per_arm // 2)):
            pool = [row for row in candidates if row["variant"] == variant
                    and row["run_id"].endswith("-r{}".format(repeat))]
            positive = [row for row in pool if row["judge_same"]]
            negative = [row for row in pool if not row["judge_same"]]
            rng.shuffle(positive)
            rng.shuffle(negative)
            chosen = positive[:(quota + 1) // 2] + negative[:quota // 2]
            used = {(row["run_id"], row["first_seq"], row["later_seq"]) for row in chosen}
            remaining = [row for row in pool if
                         (row["run_id"], row["first_seq"], row["later_seq"]) not in used]
            rng.shuffle(remaining)
            chosen += remaining[:quota - len(chosen)]
            selected.extend(chosen)
    rng.shuffle(selected)
    blind = ["# 004 成题对盲评", "",
             "只依据原文、题干与答案，将每对标为 `同一`、`部分重合`、`不同` 或 `不确定`。",
             "不要推断实验臂或模型预测；不确定请写原因。这个分层样本不能估总体重复率。", "",
             "| 编号 | 人工判断 | 备注 |", "|---|---|---|"]
    key = []
    for index, row in enumerate(selected, 1):
        pair_id = "P{:02d}".format(index)
        blind.append("| {} |  |  |".format(pair_id))
        key.append({name: row[name] for name in
                    ("variant", "run_id", "first_seq", "later_seq", "judge_same",
                     "pass_disagreement", "key_collision", "partial_boundary")})
        key[-1]["pair_id"] = pair_id
        key[-1]["repeat"] = int(row["run_id"].rsplit("-r", 1)[1])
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
