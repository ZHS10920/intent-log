"""Offline, cache-miss/peak-price budget preflight (AC-24)."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
from threading import Lock
import time

from intentlog.domain import BudgetError, ModelTransportError


WORKER_MAX_TOKENS = 300
ITEM_JUDGE_MAX_TOKENS = 1600
INTENT_JUDGE_MAX_TOKENS = 1600


@dataclass(frozen=True)
class Pricing:
    input_usd_per_million: Decimal = Decimal("0.30")
    output_usd_per_million: Decimal = Decimal("1.20")
    usd_cny: Decimal = Decimal("8")


def estimate_run_cost(material_text, n, variant, pricing=None):
    """Upper estimate from output caps and a deliberately high text-token ratio.

    DeepSeek describes roughly 0.3 tokens per English character. The 0.4
    multiplier plus fixed overhead is a local planning assumption, not a
    guarantee about its tokenizer or final invoice.
    """
    pricing = pricing or Pricing()
    base_tokens = int((Decimal(len(material_text) + 1000) * Decimal("0.4")).to_integral_value(rounding=ROUND_CEILING))
    worker_input = n * base_tokens
    if variant == "C1":
        worker_input += WORKER_MAX_TOKENS * n * (n - 1) // 2
    judge_input = 2 * (n * WORKER_MAX_TOKENS + 2000) + max(n - 1, 0) * 2 * WORKER_MAX_TOKENS + 1000
    output = n * WORKER_MAX_TOKENS + 2 * ITEM_JUDGE_MAX_TOKENS + INTENT_JUDGE_MAX_TOKENS
    dollars = (
        Decimal(worker_input + judge_input) * pricing.input_usd_per_million
        + Decimal(output) * pricing.output_usd_per_million
    ) / Decimal(1_000_000)
    return dollars * pricing.usd_cny


def estimate_scan_cost(domain, material, n, ks, variants, repeats):
    estimates = [domain.estimate_cost(n, material, variant=variant) for _ in range(repeats) for variant in variants for _ in ks]
    return sum(estimates, Decimal("0"))


def require_budget(scan_estimate, scan_limit, run_estimates, run_limit):
    if scan_estimate > scan_limit:
        raise BudgetError("estimated scan cost {} CNY exceeds {} CNY limit".format(scan_estimate, scan_limit))
    largest = max(run_estimates, default=Decimal("0"))
    if largest > run_limit:
        raise BudgetError("estimated run cost {} CNY exceeds {} CNY limit".format(largest, run_limit))


def estimate_intent_first_run_cost(material_text, n, pricing=None, max_attempts=3):
    """Spec 003 planning estimate for proposal, arbitration, expansion and judges."""
    if n < 1 or max_attempts < 1:
        raise ValueError("invalid intent-first estimate")
    pricing = pricing or Pricing()
    base = int((Decimal(len(material_text) + 1000) * Decimal("0.4")).to_integral_value(rounding=ROUND_CEILING))
    attempts = n * max_attempts
    proposal_input = attempts * (base + n * WORKER_MAX_TOKENS
                                 + (max_attempts - 1) * WORKER_MAX_TOKENS)
    arbitration_input = attempts * (1000 + n * WORKER_MAX_TOKENS + 150)
    expansion_input = n * (base + WORKER_MAX_TOKENS)
    judge_input = 2 * (n * WORKER_MAX_TOKENS + 2000) + max(n - 1, 0) * 2 * WORKER_MAX_TOKENS + 1000
    drift_input = n * (WORKER_MAX_TOKENS * 2) + 1000
    outputs = attempts * 150 + attempts * 200 + n * WORKER_MAX_TOKENS
    outputs += 2 * ITEM_JUDGE_MAX_TOKENS + INTENT_JUDGE_MAX_TOKENS + 1600
    judge_input += 2 * (n * WORKER_MAX_TOKENS + 2000)
    outputs += 2 * ITEM_JUDGE_MAX_TOKENS
    return (
        Decimal(proposal_input + arbitration_input + expansion_input + judge_input + drift_input)
        * pricing.input_usd_per_million
        + Decimal(outputs) * pricing.output_usd_per_million
    ) / Decimal(1_000_000) * pricing.usd_cny


def estimate_item_judge_retry_cost(n, pricing=None):
    """Two possible corrective requests, one for each item-judge pass."""
    pricing = pricing or Pricing()
    inputs = 2 * (n * WORKER_MAX_TOKENS + 2000)
    outputs = 2 * ITEM_JUDGE_MAX_TOKENS
    return (Decimal(inputs) * pricing.input_usd_per_million
            + Decimal(outputs) * pricing.output_usd_per_million) / Decimal(1_000_000) * pricing.usd_cny


def estimate_revised_run_cost(material_text, n, pricing=None, max_attempts=3):
    """Spec 004 I2: replace worker retries with bounded reviser requests."""
    pricing = pricing or Pricing()
    base = estimate_intent_first_run_cost(material_text, n, pricing, max_attempts)
    extra_input = n * (max_attempts - 1) * 1000
    return base + (Decimal(extra_input) * pricing.input_usd_per_million
                   / Decimal(1_000_000) * pricing.usd_cny)


class BudgetLedger:
    """Thread-safe pre-request reservations shared by all runs of one scan."""

    def __init__(self, scan_limit, run_limit, pricing=None):
        self.scan_limit = Decimal(scan_limit)
        self.run_limit = Decimal(run_limit)
        self.pricing = pricing or Pricing()
        self.lock = Lock()
        self._next_id = 0
        self._reservations = {}
        self._spent = {}

    def _cost(self, input_tokens, output_tokens):
        return (
            Decimal(input_tokens) * self.pricing.input_usd_per_million
            + Decimal(output_tokens) * self.pricing.output_usd_per_million
        ) / Decimal(1_000_000) * self.pricing.usd_cny

    def reserve(self, run_id, system, user, max_tokens):
        estimated_input = int((Decimal(len(system) + len(user) + 1000) * Decimal("0.4"))
                              .to_integral_value(rounding=ROUND_CEILING))
        amount = self._cost(estimated_input, max_tokens)
        with self.lock:
            all_reserved = sum((value[1] for value in self._reservations.values()), Decimal("0"))
            run_reserved = sum((value[1] for value in self._reservations.values() if value[0] == run_id),
                               Decimal("0"))
            all_spent = sum(self._spent.values(), Decimal("0"))
            if all_spent + all_reserved + amount > self.scan_limit:
                raise BudgetError("scan budget gate refused request")
            if self._spent.get(run_id, Decimal("0")) + run_reserved + amount > self.run_limit:
                raise BudgetError("run budget gate refused request")
            self._next_id += 1
            reservation_id = self._next_id
            self._reservations[reservation_id] = (run_id, amount)
            return reservation_id

    def settle(self, reservation_id, usage):
        with self.lock:
            run_id, _ = self._reservations.pop(reservation_id)
            actual = self._cost(int(usage["prompt_tokens"]), int(usage["completion_tokens"]))
            self._spent[run_id] = self._spent.get(run_id, Decimal("0")) + actual

    def spent_for(self, run_id):
        with self.lock:
            return self._spent.get(run_id, Decimal("0"))

    def reserved_for(self, run_id):
        with self.lock:
            return sum((amount for owner, amount in self._reservations.values() if owner == run_id),
                       Decimal("0"))


class BudgetedClient:
    def __init__(self, client, ledger, run_id, sleeper=None):
        self.client = client
        self.ledger = ledger
        self.run_id = run_id
        self.sleeper = sleeper or time.sleep

    def complete(self, system_prompt, user_prompt, max_tokens):
        for attempt in range(4):
            reservation = self.ledger.reserve(self.run_id, system_prompt, user_prompt, max_tokens)
            try:
                result = self.client.complete(system_prompt, user_prompt, max_tokens)
            except BaseException as error:
                usage = getattr(error, "usage", None)
                if usage is not None:
                    self.ledger.settle(reservation, usage)
                retryable = isinstance(error, ModelTransportError) and (
                    error.status is None or error.status == 429 or error.status >= 500
                )
                if retryable and attempt < 3:
                    self.sleeper(2 ** attempt)
                    continue
                raise
            self.ledger.settle(reservation, result.usage)
            return result
