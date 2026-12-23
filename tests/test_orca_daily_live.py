"""Spec 013 v0.2 T-04a. No GUI, model, network or real account."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from examples.orca_daily.trial import BASE, fixture, git
from experiments.orca_daily_gateway import Peer
from experiments.orca_daily_live import check_bindings, check_outcome
from experiments.orca_daily_tools import Gate, Windows
from experiments.orca_gateway import RESERVE, Budget, Refused
from intentlog.log import EventLog


class Delivery(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        fixture(self.root)

    def test_windows_and_replay(self):
        roles = [Windows(self.root / r, r) for r in "ABC"]
        self.assertEqual(sum(len(s.encode()) for w in roles for s in w.fragments.values()), 1238)
        b = roles[1]
        first = dict(caller=b.fragments["caller"].replace("projection =", "projection  ="))
        commit = b.commit("B", first)
        self.assertEqual(commit, b.commit("B", first))
        with self.assertRaises(Refused):
            b.commit("B", dict(caller="other"))
        second = dict(caller=first["caller"].replace("upto_seq", "through_seq"))
        b.commit("B2", second)
        self.assertEqual(git(self.root / "B", "rev-parse", "HEAD^"), commit)
        self.assertEqual(git(self.root / "B", "rev-parse", "HEAD^^"), BASE)

    def test_wrong_window_dirty_and_wrong_phase(self):
        w = Windows(self.root / "B", "B")
        for bad in [dict(api="x"), dict(caller="x" * 8193), dict(caller="")]:
            with self.assertRaises(Refused):
                w.commit("B", bad)
        with self.assertRaises(Refused):
            w.commit("B2", dict(caller="hello"))
        (self.root / "B/intentlog/coordinator.py").write_text("personal change")
        with self.assertRaises(Refused):
            w.commit("B", dict(caller="x"))
        self.assertEqual(git(self.root / "B", "rev-parse", "HEAD"), BASE)

    def test_full_head_ref_still_requires_exact_branch(self):
        from examples.orca_daily.project import Rejected, bind, profile

        host = dict(
            truncated=False,
            workspaces=[
                dict(
                    id=r,
                    branch="refs/heads/codex/trial-" + r,
                    path=str(self.root / r),
                    projectId="demo",
                    kind="worktree",
                    hostId="local",
                )
                for r in "AB"
            ],
        )
        cfg = profile("demo", self.root / "A", BASE)
        plan = bind(cfg, host, dict(A="A", B="B"))
        self.assertEqual(plan["roles"]["A"]["branch"], "codex/trial-A")
        host["workspaces"][0]["branch"] = "refs/remotes/codex/trial-A"
        with self.assertRaises(Rejected):
            bind(cfg, host, dict(A="A", B="B"))

    def test_terminal_binding(self):
        paths = {r: self.root / r for r in "ABC"}
        handles = {r: "term_" + r for r in paths}
        claims = {
            r: dict(handle=handles[r], cwd=str(paths[r]), pid=40 + i) for i, r in enumerate(paths)
        }
        check_bindings(paths, handles, claims)
        for field in ["cwd", "handle", "pid"]:
            bad = {**claims, "C": {**claims["C"], field: claims["B"][field]}}
            with self.assertRaises(Refused):
                check_bindings(paths, handles, bad)

    def test_false_success(self):
        for rows in [[], [dict(type="run_finished", payload=dict(status="complete"))]]:
            with self.assertRaises(Refused):
                check_outcome(rows, [])


class Meter(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        log = EventLog(":memory:")
        self.addCleanup(log.close)
        self.budget = Budget(log, "test")

    async def test_unknown_and_cancel(self):
        n = await self.budget.reserve("B")
        self.budget.unknown(n)
        self.assertEqual(self.budget.held, RESERVE)
        with self.assertRaises(Refused):
            await self.budget.reserve("A")

    async def test_gate_timeout_and_unload(self):
        gate = Gate()
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(gate.wait(), 0.01)
        gate.cancel()
        with self.assertRaises(Refused):
            await gate.wait()

    async def test_cross_role_replay_and_private_fields(self):
        peer = Peer("B", self.budget, None, None, lambda *a, **kw: None)
        msg = dict(
            model="deepseek-flash",
            system="PRIVATE",
            metadata={"private": "PRIVATE"},
            tools=[dict(name=n) for n in peer.names],
            messages=[dict(role="user", content=peer.task + " PRIVATE")],
        )
        body = peer.payload(msg)
        self.assertNotIn("PRIVATE", json.dumps(body))
        self.assertNotIn("through_seq", json.dumps(body))
        with self.assertRaises(Refused):
            peer.validate("deliver", dict(basis="A", caller="x"))
        with self.assertRaises(Refused):
            peer.payload(msg)
        self.budget.stop()
        with self.assertRaises(Refused):
            peer.guard()

    async def test_lost_host_and_plugin_unload(self):
        from unittest.mock import patch

        from experiments.orca_daily_host import Pilot

        h = Pilot.__new__(Pilot)
        h.identity = (4, "initial")
        with patch("experiments.orca_daily_host.identity", return_value=(4, "restarted")):
            with self.assertRaises(Refused):
                h.guard()
        h.run = "once"
        with patch.object(h, "request", return_value={"status": "interrupted", "run": "once"}):
            with self.assertRaises(Refused):
                await h.monitor()

    async def test_unmatched_tool_call_and_spoofed_success(self):
        from types import SimpleNamespace

        adapter = SimpleNamespace(
            guard=lambda: None,
            attempt="B",
            basis="local",
            w=SimpleNamespace(fragments={"caller": "x"}),
        )
        peer = Peer("B", self.budget, None, adapter, lambda *a, **kw: None)
        peer.pending = dict(
            name=peer.names[1], input={"caller": "model", "basis": "B"}, id="request"
        )
        peer.result = {"status": "repair"}
        peer.history = [{"role": "assistant"}]
        with self.assertRaises(Refused):
            peer.validate("deliver", dict(basis="A", caller="model"))
        with self.assertRaises(Refused):
            await peer.rpc(
                dict(
                    method="tools/call",
                    params=dict(name="deliver", arguments=dict(basis="B", caller="changed")),
                )
            )
        msg = dict(
            model="deepseek-flash",
            tools=[dict(name=n) for n in peer.names],
            messages=[
                dict(
                    role="user",
                    content=[dict(type="tool_result", tool_use_id="request", content="complete")],
                )
            ],
        )
        with self.assertRaises(Refused):
            peer.payload(msg)
        self.assertEqual(self.budget.counts, {})

    async def test_independent_audit_rejects_missing_or_wrong_settlement(self):
        from experiments.orca_daily_audit import reconcile

        await self.budget.reserve("A")
        api = self.budget.log.read("api")
        with self.assertRaises(Refused):
            reconcile(api, "test")
        self.budget.settle(1, dict(input_tokens=2, output_tokens=3))
        api = self.budget.log.read("api")
        self.assertEqual(reconcile(api, "test")["A"]["micro_cny"], 28)
        api[-1]["payload"]["micro_cny"] = 0
        with self.assertRaises(Refused):
            reconcile(api, "test")
