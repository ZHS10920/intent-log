"""006 AC-01/12/13: immutable grid, attempt-level budgets, failed transport holds."""

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from experiments.local_repair_sweep import PhaseBudget, MeteredClient, configurations, preflight
from intentlog.domain import BudgetError, ModelTransportError, RawOutput


class SweepTests(unittest.TestCase):
    def test_frozen_matrix_and_preflight_prices(self):
        jobs = configurations(False)
        self.assertEqual(len(jobs), 16)
        self.assertEqual(len(set(jobs)), 16)
        self.assertEqual(configurations(True), [('L', 'H', 1), ('L', 'N', 1)])
        estimate = preflight()
        self.assertEqual(estimate['max_run_cny'], '1.4155776')
        self.assertEqual(estimate['max_stage_cny'], '25.4803968')

    def test_over_budget_refuses_before_request_and_ledger_reloads(self):
        class Never:
            def complete(self, *args):
                raise AssertionError('must not send')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'meter.jsonl'
            ledger = PhaseBudget(path, total_limit=Decimal('0.001'))
            client = MeteredClient(Never(), ledger, 'run', 'pilot', sleeper=lambda _: None)
            with self.assertRaises(BudgetError):
                client.complete('s', 'u', 1024)
            self.assertEqual(ledger.summary('run')['http_attempts'], 0)

    def test_unknown_transport_reservation_survives_restart_and_retries_count(self):
        class Once:
            calls = 0
            def complete(self, *args):
                self.calls += 1
                if self.calls == 1:
                    raise ModelTransportError('transport interrupted')
                return RawOutput('{"artifact": {}}', {'prompt_tokens': 20, 'completion_tokens': 5}, 0)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'meter.jsonl'
            ledger = PhaseBudget(path)
            client = MeteredClient(Once(), ledger, 'run', 'pilot', sleeper=lambda _: None)
            client.complete('s', 'u', 1024)
            summary = PhaseBudget(path).summary('run')
            self.assertEqual(summary['http_attempts'], 2)
            self.assertEqual(summary['unknown_usage_calls'], 1)
            self.assertGreater(Decimal(summary['reserved_cny']), 0)
            self.assertGreater(Decimal(summary['accounted_cny']), 0)

    def test_initial_prompt_does_not_leak_future_migration(self):
        from domains.d2_api import APIRepairDomain
        domain = APIRepairDomain(None, None)
        _, user = domain.prompt('client.py', {'scenario': 'H', 'contract': domain.initial()}, False)
        self.assertNotIn('settled', user)
        self.assertNotIn('state"', user)


if __name__ == '__main__':
    unittest.main()
