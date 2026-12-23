"""014 v0.2. Offline checks do not require the public repository."""

import unittest

from examples.orca_daily.existing import (
    authorize_repair,
    inventory,
    pinned,
    validate_result,
)
from examples.orca_daily.project import Rejected


class ExistingTests(unittest.TestCase):
    def test_ac09_pinned(self):
        with self.assertRaises(Rejected):
            pinned({})
        with self.assertRaises(Rejected):
            pinned({"tests/__init__.py": "tampered"})

    def test_ac10_inventory(self):
        body = (
            "from unittest import TestCase\nclass Group(TestCase):\n    def test_ok(self): pass\n"
        )
        self.assertEqual(inventory({"tests/test_x.py": body}), ["tests.test_x.Group.test_ok"])
        for extra in ["    def test_ok(self): pass", "    def test_extra(self, needed): pass"]:
            with self.assertRaises(Rejected):
                inventory({"tests/test_x.py": body + extra})

    def test_ac12_missing_or_unknown(self):
        for statuses in ({}, {"x": "skip"}, {"x": "ok", "y": "ok"}, {"x": "error"}):
            with self.assertRaises(Rejected):
                validate_result(["x"], statuses)

    def test_ac11_matrix(self):
        ok = set()
        fail = {"x"}
        for groups, edges in [
            ([ok, ok, fail, fail], fail),
            ([ok, fail, ok, fail], fail),
            ([ok, ok, ok, fail], ok),
            ([fail, ok, ok, fail], fail),
        ]:
            with self.assertRaises(Rejected):
                authorize_repair(groups, edges, fail)
        authorize_repair([ok, ok, ok, fail], fail, fail)

    def test_ac12_clock_only(self):
        from examples.orca_daily.existing import CLOCK, retest_clock

        calls = []

        def run(candidate):
            calls.append(candidate)
            return set()

        self.assertTrue(retest_clock({CLOCK}, "current", run))
        self.assertEqual(calls, [None, "current", None, "current"])
        self.assertFalse(retest_clock({CLOCK, "other"}, "current", run))
        self.assertEqual(len(calls), 4)
        with self.assertRaises(Rejected):
            retest_clock({CLOCK}, "current", lambda candidate: {CLOCK})

    def test_ac12_windows(self):
        from examples.orca_daily.existing import safe_fragment

        for text in [
            "    import os",
            "    return globals()",
            "    a.x = 2",
            "    return iter.__class__",
            "    return list(it)\ndef other(): pass",
            '    return eval("True")',
        ]:
            with self.assertRaises(Rejected):
                safe_fragment("B", text)

    def test_ac14_outcome_rejects_missing(self):
        from experiments.orca_existing_agents import outcome
        from experiments.orca_gateway import Refused

        with self.assertRaises(Refused):
            outcome([], [])

    def test_ac14_scoped_fragments(self):
        from examples.orca_daily.existing import BLOBS
        from experiments.orca_existing_agents import material

        with self.assertRaises(Rejected):
            material(dict.fromkeys(BLOBS, "other"), "B")

    def test_ac12_instrumentation(self):
        from examples.orca_daily.existing_runner import instrumented

        self.assertFalse(instrumented())

    def test_ac14_pilot_gate(self):
        from experiments.orca_existing_tests import approve_offline
        from experiments.orca_gateway import Refused

        with self.assertRaises(Refused):
            approve_offline({"version": "wrong"})


class FormatTests(unittest.IsolatedAsyncioTestCase):
    def adapter(self, role="C"):
        from unittest.mock import Mock
        from experiments.orca_daily_tools import Gate
        from experiments.orca_existing_agents import ExistingAdapter, Fragments
        from examples.orca_daily.existing import WINDOWS

        self.events = []
        w = Fragments.__new__(Fragments)
        name, lo, hi = WINDOWS[role]
        w.role = role
        w.context = ["", "class NthTests(TestCase):\n    pass\n"]
        left = "\n" * (lo - 3) + ("class NthTests(TestCase):\n    pass\n" if role == "C" else "def spy():\n    pass\n")
        w.edges = {"patch": (name, left, "")}
        w.base = {name: left + "\n" * (hi - lo + 1)}
        w.verify = Mock()
        gate = Gate()
        gate.mode = "N"
        adapter = ExistingAdapter(
            w, ".", "test", gate, lambda kind, **data: self.events.append((kind, data)),
            lambda: None, lambda: [],
        )
        adapter.basis = "original"
        return adapter

    async def test_ac15_scope_and_unknown_stop_without_raw_data(self):
        from unittest.mock import patch
        from experiments.orca_gateway import Refused

        for code in ("outside_scope", "private text /tmp/xxx", "signature", "attribute"):
            adapter = self.adapter()
            with patch("experiments.orca_existing_agents.window", side_effect=Rejected(code)):
                with self.assertRaises(Refused):
                    await adapter.call("deliver", dict(basis="C", patch="private candidate"))
            self.assertEqual(self.events[0][1]["reason"], "unknown" if "private" in code else code)
            self.assertFalse(self.events[0][1]["retry"])
            self.assertNotIn("private", str(self.events))

    async def test_ac16_once_no_write_same_basis(self):
        from experiments.orca_gateway import Refused

        for bad, code in [
            ("def test_x(self):\n    x = 1", "method_scope"),
            ("    def test_x(self)\n        x = 1", "syntax"),
            ("class NthTests:\n    def test_x(self):\n        x = 1", "definition"),
        ]:
            adapter = self.adapter()
            args = dict(basis="C", patch=bad)
            answer = await adapter.call("deliver", args)
            self.assertEqual((answer["status"], answer["basis"], answer["reason"]),
                             ("format_error", "C", code))
            self.assertEqual(adapter.basis, "original")
            self.assertFalse(adapter.done)
            with self.assertRaises(Refused):
                await adapter.call("deliver", args)
            self.assertEqual([k for k, _ in self.events], ["patch_rejected", "tool_result", "patch_rejected"])

    async def test_ac16_unsafe_never_retried(self):
        from experiments.orca_gateway import Refused

        adapter = self.adapter()
        with self.assertRaises(Refused):
            await adapter.call("deliver", dict(basis="C", patch="    def test_x(self):\n        import os"))
        self.assertEqual(self.events[0][1]["reason"], "unsafe_statement")
        self.assertFalse(self.events[0][1]["retry"])

    async def test_ac16_class_wrapper_cannot_hide_unsafe_code(self):
        from experiments.orca_gateway import Refused

        adapter = self.adapter()
        with self.assertRaises(Refused):
            await adapter.call("deliver", dict(
                basis="C", patch="class NthTests:\n    def test_x(self):\n        import os"
            ))
        self.assertFalse(self.events[0][1]["retry"])

    async def test_ac16_unchanged_context_is_not_an_edit(self):
        adapter = self.adapter()
        old = "class NthTests(TestCase):\n    def test_old(self): pass\n"
        adapter.w.context = ["", old]
        response = await adapter.call("deliver", dict(
            basis="C", patch=old + "\n    def test_x(self):\n        x = 1"
        ))
        self.assertEqual(response["status"], "format_error")

    async def test_ac16_b2_shares_allowance(self):
        from experiments.orca_gateway import Refused

        adapter = self.adapter("B")
        await adapter.call("deliver", dict(basis="B", patch="return x"))
        adapter.attempt = "B2"
        with self.assertRaises(Refused):
            await adapter.call("deliver", dict(basis="B2", patch="return y"))

    async def test_ac17_carry_and_throttle(self):
        import asyncio
        import tempfile
        from pathlib import Path
        from intentlog.log import EventLog
        from experiments.orca_existing_tests import RETEST_LIMIT, verify_previous
        from experiments.orca_gateway import Budget, Refused

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.db"
            log = EventLog(path)
            self.addCleanup(log.close)
            with self.assertRaises(Refused):
                verify_previous(path)
            self.assertEqual(RETEST_LIMIT, 14746424)
            budget = Budget(log, "N", limit=RETEST_LIMIT)
            first = await budget.reserve("A")
            await budget.reserve("B")
            third = asyncio.create_task(budget.reserve("C"))
            await asyncio.sleep(0)
            self.assertFalse(third.done())
            budget.settle(first, dict(input_tokens=10, output_tokens=1))
            await asyncio.wait_for(third, 1)
            budget.unknown(third.result())
            with self.assertRaises(Refused):
                Budget(log, "F", limit=RETEST_LIMIT)

    async def test_ac15_definition_shapes(self):
        from experiments.orca_gateway import Refused

        for code, shape, retry in (
            ("items = iter(range(6))\nself.assertEqual(next(items), 0)", "body_only", True),
            ('class NthTests(TestCase):\n    """group"""\n    def test_x(self):\n        x = 1', "class_wrapper", True),
            ("class Other:\n    def test_x(self):\n        x = 1", "other_class", False),
            ("def test_x(self): pass\ndef test_y(self): pass", "multiple_definitions", False),
            ("import os", "other_structure", False),
            ("# no test", "empty", False),
        ):
            adapter = self.adapter()
            args = dict(basis="C", patch=code)
            if retry:
                result = await adapter.call("deliver", args)
                self.assertEqual(result["status"], "format_error")
            else:
                with self.assertRaises(Refused):
                    await adapter.call("deliver", args)
            self.assertEqual(self.events[0][1]["shape"], shape)
            self.assertEqual(self.events[0][1]["retry"], retry)
            self.assertNotIn(code, str(self.events))
