"""One bounded transport diagnostic; print status and usage only, never content."""

import json
from decimal import Decimal
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from intentlog.budget import BudgetLedger, BudgetedClient
from intentlog.deepseek import DeepSeekClient
from intentlog.domain import BudgetError, ModelTransportError


def main():
    ledger = BudgetLedger(scan_limit=Decimal("0.05"), run_limit=Decimal("0.05"))
    client = BudgetedClient(DeepSeekClient(), ledger, "transport-check")
    try:
        result = client.complete("Return a JSON object with key ok and boolean true.", "ping", 20)
    except ModelTransportError as error:
        report = {"status": "http" if error.status is not None else "transport_error",
                  "http_status": error.status}
    except BudgetError:
        report = {"status": "budget_refused"}
    else:
        report = {"status": "ok", "usage": result.usage}
    report["accounted_cny"] = str(ledger.spent_for("transport-check"))
    report["reserved_cny"] = str(ledger.reserved_for("transport-check"))
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
