"""014 AC-18/19. Metering only, without a provider, subprocess or local listener."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from experiments.orca_daily_gateway import Peer
from experiments.orca_gateway import Budget, MODEL, RESERVE, Refused
from intentlog.log import EventLog


class Settlement(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.log = EventLog(":memory:", clock=lambda: 0)
        self.addCleanup(self.log.close)
        self.budget = Budget(self.log, "test")
        self.usage = dict(input_tokens=10, output_tokens=2, cache_read_input_tokens=4)

    def entries(self):
        return [e["type"] for e in self.log.read("api")]

    async def stop_during_call(self, usage, timeout=False):
        record = Mock()
        peer = Peer("C", self.budget, None, None, record)
        peer.server = Mock(wait_closed=AsyncMock())
        peer.ready.set()
        peer.drain_seconds = 0 if timeout else 15
        sent, release = asyncio.Event(), asyncio.Event()

        async def delayed(send, body):
            sent.set()
            await release.wait()
            return dict(usage=usage, content="private")

        request = dict(model=MODEL, messages=[dict(role="user", content=peer.task)],
                       tools=[dict(name=n) for n in peer.names])
        with patch("experiments.orca_daily_gateway.asyncio.to_thread", delayed):
            task = asyncio.create_task(peer.messages(request))
            peer.open_calls.add(task)
            await asyncio.wait_for(sent.wait(), 1)
            closing = asyncio.create_task(peer.close())
            await asyncio.sleep(0)
            self.assertTrue(self.budget.stopped)
            with self.assertRaises(Refused):
                await self.budget.reserve("A")
            if not timeout:
                release.set()
            await closing
            release.set()
            self.assertTrue(task.done())
            self.assertTrue(task.cancelled() or isinstance(task.exception(), Refused))
            self.assertIsNone(peer.pending)
            self.assertNotIn("private", str(record.mock_calls) + str(self.log.read("api")))

    async def test_ac18_interrupted_receipt_settled_once(self):
        await self.stop_during_call(self.usage)
        self.assertEqual(self.entries(), ["reserved", "settled"])
        self.assertEqual((self.budget.spent, self.budget.held), (44, 0))
        self.assertEqual(Budget(self.log, "next").spent, 44)

    async def test_ac18_timeout_retains_hold_and_ignores_late_receipt(self):
        await self.stop_during_call(self.usage, timeout=True)
        with self.assertRaises(Refused):
            self.budget.settle(1, self.usage)
        self.assertEqual(self.entries(), ["reserved", "unknown"])
        self.assertEqual(self.budget.held, RESERVE)
        with self.assertRaises(Refused):
            Budget(self.log, "next")

    async def test_ac18_missing_usage(self):
        await self.stop_during_call(None)
        self.assertEqual(self.entries(), ["reserved", "unknown"])
        self.assertEqual(self.budget.held, RESERVE)

    async def test_ac19_fixed_request_cap(self):
        from experiments.orca_existing_agents import ExistingBudget
        from experiments.orca_existing_tests import LIVE_LIMIT

        self.assertEqual(LIVE_LIMIT, 4254288)
        b = ExistingBudget(self.log, "N", limit=LIVE_LIMIT)
        body = dict(model=MODEL, max_tokens=4096, thinking=dict(type="disabled"))
        for wrong in (dict(max_tokens=4097), dict(model="other"), dict(thinking={"type": "enabled"})):
            with self.assertRaises(Refused):
                await b.reserve("A", body={**body, **wrong})
        self.assertEqual(self.entries(), [])
        first = await b.reserve("A", body=body)
        self.assertEqual(b.held, 2129920)
        waiting = asyncio.create_task(b.reserve("B", body=body))
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        b.settle(first, self.usage)
        second = await asyncio.wait_for(waiting, 1)
        with self.assertRaises(Refused):
            b.settle(second, dict(input_tokens=1, output_tokens=4097))
        b.unknown(second)
        self.assertEqual(b.held, 2129920)
        self.assertEqual(self.log.read("api")[-1]["payload"]["micro_cny"], b.held)
        with self.assertRaises(Refused):
            ExistingBudget(self.log, "F", limit=LIVE_LIMIT)

    async def test_ac19_changed_prior_ledger_blocks(self):
        from experiments.orca_existing_tests import verify_carry
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            for name in ("pilot.sqlite", "pilot-v03.sqlite"):
                EventLog(Path(folder) / name).close()
            with self.assertRaises(Refused):
                verify_carry(Path(folder))

    async def test_ac18_http_stop_does_not_forward_response(self):
        import json
        from experiments.orca_existing_agents import ExistingBudget
        from experiments.orca_existing_tests import LIVE_LIMIT

        budget = ExistingBudget(self.log, "test", limit=LIVE_LIMIT)
        record = Mock()
        peer = Peer("C", budget, None, None, record)
        peer.server = Mock(wait_closed=AsyncMock())
        peer.ready.set()
        sent, release = asyncio.Event(), asyncio.Event()

        async def delayed(send, body):
            sent.set()
            await release.wait()
            return dict(model=MODEL, usage=self.usage, content="private")

        reader = asyncio.StreamReader()
        writer = Mock(drain=AsyncMock())
        data = json.dumps(dict(
            model=MODEL, messages=[dict(role="user", content=peer.task)],
            tools=[dict(name=n) for n in peer.names],
        )).encode()
        reader.feed_data((
            f"POST /v1/messages HTTP/1.1\r\nAuthorization: Bearer {peer.key}\r\n"
            f"Content-Length: {len(data)}\r\n\r\n"
        ).encode() + data)
        with patch("experiments.orca_daily_gateway.asyncio.to_thread", delayed):
            task = asyncio.create_task(peer.handle(reader, writer))
            await asyncio.wait_for(sent.wait(), 1)
            waiting = asyncio.create_task(budget.reserve(
                "A", body=dict(model=MODEL, max_tokens=4096, thinking={"type": "disabled"})
            ))
            closing = asyncio.create_task(peer.close())
            await asyncio.sleep(0)
            release.set()
            await closing
            await task
            with self.assertRaises(Refused):
                await waiting
        self.assertFalse(peer.open_calls)
        self.assertEqual(self.entries(), ["reserved", "settled"])
        self.assertEqual(budget.held, 0)
        self.assertEqual(budget.spent, 44)
        self.assertIn("settled_after_stop", str(record.mock_calls))
        self.assertNotIn("private", str(writer.mock_calls))
        self.assertIn(b"400 Bad Request", writer.write.call_args.args[0])
