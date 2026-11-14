"""Spec 003 AC-07–08: compare completed runs without hiding quota shortfalls."""

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from domains.d1_text import D1Text
from domains.d4_sim import D4Sim
from experiments.intent_first_sweep import run_grid
from intentlog.domain import BudgetError


class IntentSweepTests(unittest.TestCase):
    def test_d4_pilot_and_interleaved_grid_write_reviewable_rows(self):
        def factory(index, run_id, ledger):
            return D4Sim(m=20, p=0.8, q=0.1, seed=100 + index)

        with tempfile.TemporaryDirectory() as folder:
            pilot_out = Path(folder) / "pilot"
            pilot = run_grid(factory, "d4_sim", 8, [4], 1, pilot_out, pilot=True,
                             scan_budget=Decimal("2"), run_budget=Decimal("2"))
            self.assertEqual(len(pilot), 1)
            self.assertEqual(pilot[0]["variant"], "I1")
            self.assertIn("completed", (pilot_out / "summary.md").read_text())
            grid_out = Path(folder) / "grid"
            rows = run_grid(factory, "d4_sim", 6, [1, 4], 2, grid_out,
                            scan_budget=Decimal("90"), run_budget=Decimal("13"))
            self.assertEqual(len(rows), 8)
            self.assertEqual([row["variant"] for row in rows[:4]], ["C1", "I1", "I1", "C1"])
            self.assertTrue(all(row["completed"] <= row["target_slots"] for row in rows))
            self.assertIn("target_slots", (grid_out / "summary.md").read_text())

    def test_preflight_refuses_before_creating_artifacts(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "blocked"
            with self.assertRaises(BudgetError):
                run_grid(lambda index, run_id, ledger: D1Text(client=None),
                         "d1_text", 40, [1, 4, 40], 2, out,
                         scan_budget=Decimal("0.01"), run_budget=Decimal("13"))
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
