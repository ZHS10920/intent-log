"""012 T-04a, AC-08a/d. No Orca, credentials or models in unit tests."""
import socket
import unittest
from unittest.mock import MagicMock

from experiments.orca_probe_child import supervise
from experiments.orca_probe import validate


class ProbeTests(unittest.TestCase):
    def test_loss_and_expiry_do_not_wait_for_host_cleanup(self):
        for messages in ([b''],[b'grant\n',b''],[b'grant\n',socket.timeout()],
                         [b'unknown\n'],[socket.timeout()]):
            with self.subTest(messages=messages):
                channel = MagicMock()
                channel.makefile.return_value.__enter__.return_value.readline.side_effect = messages
                supervise(channel,{'v':1,'handle':'term_a'})
                self.assertEqual(channel.sendall.call_count, 2 if messages[0]==b'grant\n' else 1)
                channel.settimeout.assert_called()

    def test_three_signals_and_exit_are_independent(self):
        state = dict(status='matched',hook='term_a',host='term_a',process='term_a',
                     pid=123,ack=True,attempt='A',cwd='/sample',workspace='w')
        self.assertTrue(validate(state,'A','/sample'))
        for change in [dict(hook=''),dict(host='other'),dict(process=None),dict(cwd='/other'),
                       dict(status='failed'),dict(ack=False),dict(attempt='B'),dict(pid=0)]:
            self.assertFalse(validate(dict(state,**change),'A','/sample'))

    def test_exit_evidence_requires_host_loss_and_no_live_replacement(self):
        from experiments.orca_probe_run import terminal_audit
        view = dict(worktreePath='/sample/A', handle='new', connected=False,
                    writable=False, ptyId=None)
        audit = terminal_audit([view], {'/sample/A'}, {'old'})
        self.assertEqual(audit, dict(remaining=[], inactive=1))
        for change in [dict(handle='old'),dict(connected=True),dict(writable=True),dict(ptyId='new')]:
            with self.subTest(change=change):
                self.assertTrue(terminal_audit([dict(view,**change)],{'/sample/A'},{'old'})['remaining'])
