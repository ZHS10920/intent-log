"""Spec 004 AC-06–07: approved I1/I2 comparison and budget preflight."""

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from domains.d1_text import D1Text
from domains.d4_sim import D4Sim
from experiments.revised_sweep import run_grid
from intentlog.budget import estimate_revised_run_cost
from intentlog.domain import BudgetError


class RevisionSweepTests(unittest.TestCase):
    def test_planning_cost_uses_same_attempt_count_plus_reviser_overhead(self):
        domain = D1Text(client=None)
        material = domain.load_material()
        text = domain.build_input(material, [], "C1")["material_text"]
        self.assertEqual(estimate_revised_run_cost(text, 40), Decimal("10.946784"))
        self.assertEqual(estimate_revised_run_cost(text, 8), Decimal("1.1752128"))

    def test_pilot_and_interleaved_four_run_grid(self):
        def factory(index, run_id, ledger):
            return D4Sim(m=40, p=0.5, q=0, seed=20261103 + index)

        with tempfile.TemporaryDirectory() as folder:
            pilot_dir = Path(folder) / "pilot"
            pilot = run_grid(factory, "d4_sim", pilot_dir, pilot=True,
                             scan_budget=Decimal("2"), run_budget=Decimal("2"))
            self.assertEqual(len(pilot), 1)
            self.assertEqual(pilot[0]["variant"], "I2")
            self.assertEqual(pilot[0]["k"], 4)
            self.assertEqual(pilot[0]["target_slots"], 8)
            grid_dir = Path(folder) / "grid"
            rows = run_grid(factory, "d4_sim", grid_dir, pilot=False,
                            scan_budget=Decimal("50"), run_budget=Decimal("13"))
            self.assertEqual([row["variant"] for row in rows], ["I1", "I2", "I2", "I1"])
            self.assertTrue(all(row["k"] == 4 and row["target_slots"] == 40 for row in rows))
            self.assertTrue(all(row["completed"] + row["failed"] == 40 for row in rows))
            self.assertIn("revisions", (grid_dir / "summary.md").read_text())
            self.assertGreater(sum(row["revisions"] for row in rows if row["variant"] == "I2"), 0)

    def test_preflight_refuses_before_creating_output(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "blocked"
            with self.assertRaises(BudgetError):
                run_grid(lambda index, run_id, ledger: D1Text(client=None),
                         "d1_text", out, pilot=False,
                         scan_budget=Decimal("0.01"), run_budget=Decimal("13"))
            self.assertFalse(out.exists())

    def test_final_prompt_shape_is_included_in_preflight(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "prompt-bound"
            with self.assertRaises(BudgetError):
                run_grid(lambda index, run_id, ledger: D1Text(client=None),
                         "d1_text", out, pilot=False,
                         scan_budget=Decimal("43.5"), run_budget=Decimal("13"))
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
