"""Spec 003 AC-08: bounded request accounting including uncertain failures."""

import unittest
from decimal import Decimal

from intentlog.budget import BudgetLedger, BudgetedClient, Pricing, estimate_intent_first_run_cost
from intentlog.domain import BudgetError, ModelTransportError, RawOutput


class FakeClient:
    def __init__(self, failure=False):
        self.calls = 0
        self.failure = failure

    def complete(self, system, user, max_tokens):
        self.calls += 1
        if self.failure:
            raise RuntimeError("network failed")
        return RawOutput("{}", {"prompt_tokens": 20, "completion_tokens": 10}, 0.0)


class FlakyClient:
    def __init__(self):
        self.calls = 0

    def complete(self, system, user, max_tokens):
        self.calls += 1
        if self.calls == 1:
            raise ModelTransportError("model response interrupted")
        return RawOutput("{}", {"prompt_tokens": 20, "completion_tokens": 10}, 0.0)


class StatusClient:
    def __init__(self, status):
        self.status = status
        self.calls = 0

    def complete(self, system, user, max_tokens):
        self.calls += 1
        raise ModelTransportError("model HTTP {}".format(self.status), status=self.status)


class AcceptanceBudgetTests(unittest.TestCase):
    def test_offline_approved_grid_estimates(self):
        text = "x" * 14926
        self.assertEqual(estimate_intent_first_run_cost(text, 40), Decimal("10.754784"))
        self.assertEqual(estimate_intent_first_run_cost(text, 8), Decimal("1.1368128"))

    def test_per_request_reservation_and_unknown_failure_hold(self):
        pricing = Pricing()
        ledger = BudgetLedger(scan_limit=Decimal("0.01"), run_limit=Decimal("0.01"), pricing=pricing)
        okay = FakeClient()
        client = BudgetedClient(okay, ledger, "r")
        client.complete("system", "user", 100)
        self.assertEqual(okay.calls, 1)
        self.assertGreater(ledger.spent_for("r"), 0)
        self.assertEqual(ledger.reserved_for("r"), 0)
        failing = FakeClient(failure=True)
        failed_client = BudgetedClient(failing, ledger, "r")
        with self.assertRaises(RuntimeError):
            failed_client.complete("system", "user", 100)
        self.assertGreater(ledger.reserved_for("r"), 0)
        self.assertEqual(failing.calls, 1)
        with self.assertRaises(BudgetError):
            BudgetedClient(FakeClient(), BudgetLedger(Decimal("0"), Decimal("0")), "no").complete("s", "u", 10)

    def test_transport_retry_keeps_failed_reservation_and_counts_success(self):
        ledger = BudgetLedger(scan_limit=Decimal("1"), run_limit=Decimal("1"))
        flaky = FlakyClient()
        result = BudgetedClient(flaky, ledger, "r", sleeper=lambda seconds: None).complete("system", "user", 100)
        self.assertEqual(result.content, "{}")
        self.assertEqual(flaky.calls, 2)
        self.assertGreater(ledger.reserved_for("r"), 0)
        self.assertGreater(ledger.spent_for("r"), 0)

    def test_non_retryable_http_status_is_not_repeated(self):
        client = StatusClient(402)
        ledger = BudgetLedger(scan_limit=Decimal("1"), run_limit=Decimal("1"))
        with self.assertRaises(ModelTransportError):
            BudgetedClient(client, ledger, "r").complete("s", "u", 10)
        self.assertEqual(client.calls, 1)


if __name__ == "__main__":
    unittest.main()
