"""Spec 004 AC-06: fixed blind item-pair sample across both repeats and arms."""

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from domains.d4_sim import D4Sim
from experiments.revised_sweep import run_grid
from experiments.sample_004 import build_blind_sample


class RevisionSamplingTests(unittest.TestCase):
    def test_reproducible_blind_sample_preserves_arm_and_repeat_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            grid = Path(folder) / "grid"
            run_grid(lambda index, run_id, ledger: D4Sim(m=40, p=0.5, q=0.1, seed=77 + index),
                     "d4_sim", grid, scan_budget=Decimal("50"), run_budget=Decimal("13"))
            first = build_blind_sample(grid, per_arm=4, seed=20261103)
            second = build_blind_sample(grid, per_arm=4, seed=20261103)
            self.assertEqual(first, second)
            blind, key = first
            self.assertNotIn("I1", blind)
            self.assertNotIn("I2", blind)
            self.assertNotIn("judge", blind.lower())
            self.assertEqual({row["variant"] for row in key}, {"I1", "I2"})
            self.assertLessEqual(len(key), 8)
            for arm in ("I1", "I2"):
                repeats = {row["repeat"] for row in key if row["variant"] == arm}
                self.assertEqual(repeats, {1, 2})


if __name__ == "__main__":
    unittest.main()
