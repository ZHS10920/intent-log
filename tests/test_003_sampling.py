"""Spec 003 AC-01/07: reproducible blind sample without prediction leakage."""

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from domains.d4_sim import D4Sim
from experiments.intent_first_sweep import run_grid
from experiments.sample_003 import build_blind_sample


class SamplingTests(unittest.TestCase):
    def test_balanced_arm_sampling_is_reproducible_and_blind(self):
        with tempfile.TemporaryDirectory() as folder:
            grid = Path(folder) / "grid"
            run_grid(lambda index, run_id, ledger: D4Sim(m=3, p=0.5, q=0.1, seed=41 + index),
                     "d4_sim", 4, [1], 1, grid, scan_budget=Decimal("90"),
                     run_budget=Decimal("13"))
            first = build_blind_sample(grid, per_arm=2, seed=20261018)
            second = build_blind_sample(grid, per_arm=2, seed=20261018)
            self.assertEqual(first, second)
            blind, key = first
            self.assertNotIn("I1", blind)
            self.assertNotIn("C1", blind)
            self.assertNotIn("judge", blind.lower())
            self.assertLessEqual(len(key), 4)
            self.assertEqual({row["variant"] for row in key}, {"C1", "I1"})


if __name__ == "__main__":
    unittest.main()
