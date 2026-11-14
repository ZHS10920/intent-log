"""006 AC-09/10: fail closed before paid work; isolation is an integration gate."""

import tempfile
import unittest
from pathlib import Path

from experiments.local_repair_sandbox import Sandbox, SandboxUnavailable


class SandboxTests(unittest.TestCase):
    def test_missing_runtime_refuses_without_executing_payload(self):
        """AC-10: no host-execution fallback when isolation is unavailable."""
        box = Sandbox(executable="/missing/intentlog006-sandbox")
        with self.assertRaises(SandboxUnavailable):
            box.run("raise AssertionError('must never execute')", {})

    def test_path_escape_and_oversized_file_refuse_before_process(self):
        """AC-05/10: reject publication paths before any subprocess."""
        box = Sandbox(executable="/missing/intentlog006-sandbox")
        for path in ("../escape.py", "/tmp/escape.py", "nested/x.py"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                box.run("", {path: "pass"})
        with self.assertRaises(ValueError):
            box.run("", {"client.py": "x" * 16385})

    def test_failed_selfcheck_is_not_cached_as_success(self):
        """AC-10: a command returning unusable evidence never opens the gate."""
        box = Sandbox(executable="/missing/intentlog006-sandbox")
        with self.assertRaises(SandboxUnavailable):
            box.selfcheck()
        self.assertFalse(box.verified)


if __name__ == "__main__":
    unittest.main()
