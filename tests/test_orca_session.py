"""012 AC-01,06,07 coordinator shutdown and event-only projection."""
import asyncio
import os
import unittest
from unittest.mock import patch

from examples.orca_session import supervise, project
from intentlog.log import EventLog


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_eof_timeout_and_fault(self):
        async def hang(*args, **kwargs):
            await asyncio.Future()

        async def fault(*args, **kwargs):
            raise ValueError('private worker output')

        for execute,reason in [(hang,'cancelled'),(hang,'timeout'),(fault,'ValueError')]:
            with self.subTest(reason=reason):
                log = EventLog(':memory:')
                self.addCleanup(log.close)
                reader,writer = os.pipe()
                self.addCleanup(os.close,reader)
                if reason=='cancelled':
                    os.close(writer)
                else:
                    self.addCleanup(os.close,writer)
                with patch('examples.orca_session.coordinate',execute):
                    await supervise(log,dict(run='abc',mode='late',budget=1,workspace_ids=[]),
                                    reader,timeout=.05)
                rows = log.read('abc')
                self.assertEqual(len(rows),1)
                state = project(rows)
                self.assertEqual(state['status'],'interrupted')
                self.assertEqual(state['reason'],reason)
                self.assertNotIn('private',str(rows))
