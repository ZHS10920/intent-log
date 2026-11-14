"""Spec 002 AC-01–AC-04: one bounded request and safe field diagnostics."""

import asyncio
from decimal import Decimal
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from domains.d1_text import D1Text
from experiments.diagnose_d1_once import run_probe
from intentlog.domain import RawOutput


class FakeClient:
    def __init__(self, content=None, error=None):
        self.calls = 0
        self.content = content
        self.error = error

    def complete(self, system_prompt, user_prompt, max_tokens):
        self.calls += 1
        if self.error:
            raise self.error
        return RawOutput(self.content, {"prompt_tokens": 100, "completion_tokens": 30}, 0.1)


class ProbeTests(unittest.TestCase):
    def probe(self, client, **kwargs):
        return asyncio.run(run_probe(D1Text(client=client), **kwargs))

    def test_preflight_rejects_without_request(self):
        client = FakeClient("{}")
        with patch.dict(os.environ, {}, clear=True):
            result = self.probe(client, checked_input_price=Decimal("0.30"),
                                checked_output_price=Decimal("1.20"))
        self.assertEqual(result["reason"], "missing_key")
        self.assertEqual(client.calls, 0)
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "key-secret"}, clear=True):
            mismatch = self.probe(client, checked_input_price=Decimal("0.31"),
                                  checked_output_price=Decimal("1.20"))
            over_budget = self.probe(client, checked_input_price=Decimal("0.30"),
                                     checked_output_price=Decimal("1.20"),
                                     budget_cny=Decimal("0.01"))
            raised_cap = self.probe(client, checked_input_price=Decimal("0.30"),
                                    checked_output_price=Decimal("1.20"),
                                    budget_cny=Decimal("1"))
        self.assertEqual(mismatch["reason"], "price_mismatch")
        self.assertEqual(over_budget["reason"], "over_budget")
        self.assertEqual(raised_cap["reason"], "unapproved_budget")
        self.assertEqual(client.calls, 0)

    def test_one_request_reports_only_field_shape_and_usage(self):
        content = json.dumps({
            "intent": {"anchor": "paragraph 1", "question_type": "recall", "target": "PRIVATE TARGET"},
            "item": {"stem": "PRIVATE STEM", "answer": "PRIVATE ANSWER"},
        })
        client = FakeClient(content)
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "key-secret"}, clear=True):
                with patch.dict(os.environ, {"TMPDIR": folder}):
                    result = self.probe(client, checked_input_price=Decimal("0.30"),
                                        checked_output_price=Decimal("1.20"))
            self.assertEqual(list(Path(folder).iterdir()), [])
        self.assertEqual(client.calls, 1)
        self.assertEqual(result["status"], "validation_error")
        self.assertEqual(result["failed_fields"], ["anchor"])
        self.assertEqual(result["fields"]["anchor"]["type"], "str")
        self.assertEqual(result["usage"], {"prompt_tokens": 100, "completion_tokens": 30})
        report = json.dumps(result)
        for secret in ("PRIVATE TARGET", "PRIVATE STEM", "PRIVATE ANSWER", "key-secret", content):
            self.assertNotIn(secret, report)

    def test_parse_and_request_errors_do_not_leak_content(self):
        cases = ((FakeClient("PRIVATE INVALID JSON"), "parse_error"),
                 (FakeClient(error=RuntimeError("PRIVATE TRANSPORT ERROR")), "request_error"))
        for client, status in cases:
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "key-secret"}, clear=True):
                result = self.probe(client, checked_input_price=Decimal("0.30"),
                                    checked_output_price=Decimal("1.20"))
            self.assertEqual(client.calls, 1)
            self.assertEqual(result["status"], status)
            self.assertNotIn("PRIVATE", json.dumps(result))
            self.assertNotIn("key-secret", json.dumps(result))

    def test_valid_response_reports_no_failed_fields(self):
        content = json.dumps({
            "intent": {"anchor": 1, "question_type": "recall", "target": "PRIVATE TARGET"},
            "item": {"stem": "PRIVATE STEM", "answer": "PRIVATE ANSWER"},
        })
        client = FakeClient(content)
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "key-secret"}, clear=True):
            result = self.probe(client, checked_input_price=Decimal("0.30"),
                                checked_output_price=Decimal("1.20"))
        self.assertEqual(client.calls, 1)
        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["failed_fields"], [])


if __name__ == "__main__":
    unittest.main()
