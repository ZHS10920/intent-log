"""Bounded judge-v4 diagnostic on structured items from an interrupted 003 run."""

import argparse
import asyncio
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domains.d1_text import D1Text
from intentlog.budget import BudgetLedger, BudgetedClient
from intentlog.deepseek import DeepSeekClient
from intentlog.domain import BudgetError, ModelTransportError


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sqlite", type=Path)
    args = parser.parse_args(argv)
    conn = sqlite3.connect(str(args.sqlite))
    try:
        items = [
            {"seq": seq, "intent": payload["intent"], "item": payload["item"]}
            for seq, raw in conn.execute(
                "SELECT seq,payload FROM events WHERE type='item_completed' ORDER BY seq")
            for payload in [json.loads(raw)]
        ]
    finally:
        conn.close()
    ledger = BudgetLedger(Decimal("0.20"), Decimal("0.20"))
    domain = D1Text(client=BudgetedClient(DeepSeekClient(), ledger, "judge-check"))
    try:
        result = asyncio.run(domain.judge_items(items))
    except (ValueError, BudgetError, ModelTransportError) as error:
        report = {"status": type(error).__name__, "item_count": len(items)}
        if isinstance(error, ModelTransportError):
            report["http_status"] = error.status
    else:
        report = {"status": "ok", "item_count": len(items),
                  "pass1_groups": len(result["pass1"]),
                  "pass2_groups": len(result["pass2"]),
                  "intersection_groups": len(result["groups"]),
                  "usage": result["usage"]}
    report["accounted_cny"] = str(ledger.spent_for("judge-check"))
    report["reserved_cny"] = str(ledger.reserved_for("judge-check"))
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
