"""One bounded D1 worker probe; print field shapes, never model text (spec 002)."""

import argparse
import asyncio
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domains.d1_text import D1Text, QUESTION_TYPES
from intentlog.budget import Pricing, require_budget
from intentlog.deepseek import DeepSeekClient
from intentlog.domain import BudgetError, ParseError, ValidationError


APPROVED_PROBE_LIMIT_CNY = Decimal("0.10")
APPROVED_INPUT_PRICE = Decimal("0.30")
APPROVED_OUTPUT_PRICE = Decimal("1.20")


def _field_report(intent, item, paragraph_count):
    checks = (
        ("anchor", intent, lambda value: type(value) is int and 1 <= value <= paragraph_count),
        ("question_type", intent, lambda value: isinstance(value, str) and value in QUESTION_TYPES),
        ("target", intent, lambda value: isinstance(value, str) and bool(value.strip())),
        ("stem", item, lambda value: isinstance(value, str) and bool(value.strip())),
        ("answer", item, lambda value: isinstance(value, str) and bool(value.strip())),
    )
    result = {}
    for name, container, valid in checks:
        present = name in container
        value = container.get(name)
        result[name] = {
            "present": present,
            "type": type(value).__name__ if present else "missing",
            "valid": bool(present and valid(value)),
        }
    return result


async def run_probe(domain, checked_input_price, checked_output_price,
                    budget_cny=APPROVED_PROBE_LIMIT_CNY):
    """Return only safe diagnostics; generate is reached at most once."""
    if not os.environ.get("DEEPSEEK_API_KEY"):
        return {"status": "preflight_refused", "reason": "missing_key"}
    if budget_cny > APPROVED_PROBE_LIMIT_CNY or budget_cny <= 0:
        return {"status": "preflight_refused", "reason": "unapproved_budget"}
    pricing = domain.pricing
    if (checked_input_price != APPROVED_INPUT_PRICE or
            checked_output_price != APPROVED_OUTPUT_PRICE or
            pricing.input_usd_per_million != checked_input_price or
            pricing.output_usd_per_million != checked_output_price):
        return {"status": "preflight_refused", "reason": "price_mismatch"}
    material = domain.load_material()
    estimate = domain.estimate_cost(1, material, variant="C0")
    try:
        require_budget(estimate, budget_cny, [estimate], budget_cny)
    except BudgetError:
        return {"status": "preflight_refused", "reason": "over_budget"}
    worker_input = domain.build_input(material, [], "C0")
    try:
        raw = await domain.generate(worker_input)
    except ParseError:
        return {"status": "parse_error"}
    except (RuntimeError, OSError):
        return {"status": "request_error"}
    usage = {name: int(raw.usage.get(name, 0))
             for name in ("prompt_tokens", "completion_tokens")}
    try:
        intent, item = domain.parse(raw)
    except ParseError:
        return {"status": "parse_error", "usage": usage}
    fields = _field_report(intent, item, len(material.units))
    failed = [name for name, check in fields.items() if not check["valid"]]
    try:
        domain.validate(intent, item, material)
    except (ValidationError, TypeError):
        status = "validation_error"
    else:
        status = "valid" if not failed else "validation_error"
    return {"status": status, "fields": fields, "failed_fields": failed, "usage": usage}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checked-input-price", type=Decimal, required=True,
                        help="current peak cache-miss USD per million input tokens")
    parser.add_argument("--checked-output-price", type=Decimal, required=True,
                        help="current peak USD per million output tokens")
    parser.add_argument("--checked-on", required=True, help="YYYY-MM-DD date of price check")
    parser.add_argument("--usd-cny", type=Decimal, default=Decimal("8"))
    parser.add_argument("--budget-cny", type=Decimal, default=APPROVED_PROBE_LIMIT_CNY)
    args = parser.parse_args(argv)
    if args.checked_on != date.today().isoformat():
        result = {"status": "preflight_refused", "reason": "price_check_stale"}
    else:
        pricing = Pricing(usd_cny=args.usd_cny)
        result = asyncio.run(run_probe(
            D1Text(client=DeepSeekClient(), pricing=pricing),
            checked_input_price=args.checked_input_price,
            checked_output_price=args.checked_output_price,
            budget_cny=args.budget_cny,
        ))
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in ("valid", "validation_error") else 2


if __name__ == "__main__":
    raise SystemExit(main())
