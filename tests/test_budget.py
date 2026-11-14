"""AC-24: conservative offline preflight before any model request."""

import unittest
from decimal import Decimal

from domains.d1_text import D1Text
from intentlog.budget import Pricing, estimate_scan_cost, require_budget
from intentlog.domain import BudgetError


class BudgetTests(unittest.TestCase):
    def test_run_and_grid_estimate_are_positive_and_monotone(self):
        domain = D1Text(client=None)
        material = domain.load_material()
        one = domain.estimate_cost(1, material)
        forty = domain.estimate_cost(40, material)
        self.assertIsInstance(one, Decimal)
        self.assertGreater(one, 0)
        self.assertGreater(forty, one)
        self.assertGreater(estimate_scan_cost(domain, material, n=40, ks=[1, 2, 4, 8, 40], variants=["C0", "C1"], repeats=2), forty)

    def test_over_budget_refuses_before_request(self):
        pricing = Pricing(usd_cny=Decimal("8"))
        self.assertEqual(pricing.input_usd_per_million, Decimal("0.30"))
        with self.assertRaises(BudgetError):
            require_budget(Decimal("2.01"), scan_limit=Decimal("2"), run_estimates=[Decimal("1")], run_limit=Decimal("2"))
        with self.assertRaises(BudgetError):
            require_budget(Decimal("2"), scan_limit=Decimal("20"), run_estimates=[Decimal("2.01")], run_limit=Decimal("2"))
        require_budget(Decimal("19"), scan_limit=Decimal("20"), run_estimates=[Decimal("1.9")], run_limit=Decimal("2"))


if __name__ == "__main__":
    unittest.main()
