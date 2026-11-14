"""AC-16 and AC-26: offline sweep artifacts and budget refusal."""

import json
import inspect
from pathlib import Path
import tempfile
import unittest
from decimal import Decimal

from domains.d1_text import D1Text
from domains.d4_sim import D4Sim
from experiments.sweep_k import run_sweep
from intentlog.domain import BudgetError


class SweepTests(unittest.TestCase):
    def test_approved_default_scan_cap_is_30_cny(self):
        self.assertEqual(
            inspect.signature(run_sweep).parameters["scan_budget"].default,
            Decimal("30"),
        )

    def test_d4_grid_writes_each_run_and_summary(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "sweep"
            rows = run_sweep(
                domain_factory=lambda index: D4Sim(m=2, p=0.4, q=0.1, seed=11 + index),
                domain_name="d4_sim", n=3, ks=[1, 3], variants=["C0", "C1"],
                repeats=1, out=out, scan_budget=Decimal("20"), run_budget=Decimal("2"),
            )
            self.assertEqual(len(rows), 4)
            self.assertEqual(len(list(out.glob("*.sqlite"))), 4)
            report = (out / "summary.md").read_text(encoding="utf-8")
            self.assertIn("STALE", report)
            self.assertIn("SEEN_VIOLATED", report)
            self.assertIn("DRIFT", report)
            self.assertIn("UNSHARED", report)
            self.assertIn("material_hash", report)
            self.assertTrue(all("redundant" in row and "repeat" in row for row in rows))

    def test_over_budget_preflight_creates_no_artifacts_or_requests(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "should-not-exist"
            with self.assertRaises(BudgetError):
                run_sweep(
                    domain_factory=lambda index: D1Text(client=None),
                    domain_name="d1_text", n=40, ks=[1, 2, 4, 8, 40],
                    variants=["C0", "C1"], repeats=2, out=out,
                    scan_budget=Decimal("0.01"), run_budget=Decimal("2"),
                )
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
