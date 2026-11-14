"""AC-24: transport shape and secret handling without network access."""

import json
from http.client import IncompleteRead
from urllib.error import HTTPError
import os
import unittest
from unittest.mock import patch

from intentlog.deepseek import DeepSeekClient
from intentlog.domain import ModelTransportError, ParseError


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.payload


class DeepSeekClientTests(unittest.TestCase):
    def test_request_disables_thinking_and_retains_no_secret(self):
        captured = []

        def opener(request, timeout):
            captured.append(request)
            return FakeResponse({
                "choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 4},
            })

        client = DeepSeekClient(opener=opener)
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-secret-value"}):
            result = client.complete("Return JSON", "Hello", 100)
        self.assertEqual(result.content, '{"ok":true}')
        self.assertEqual(result.usage, {"prompt_tokens": 12, "completion_tokens": 4})
        request = captured[0]
        body = json.loads(request.data)
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["temperature"], 0)
        self.assertEqual(body["max_tokens"], 100)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertNotIn("test-secret-value", json.dumps(body))
        self.assertNotIn("test-secret-value", repr(client))

    def test_missing_key_fails_before_network(self):
        calls = []
        client = DeepSeekClient(opener=lambda *args, **kwargs: calls.append(1))
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                client.complete("Return JSON", "Hello", 100)
        self.assertEqual(calls, [])

    def test_incomplete_response_exposes_usage_without_raw_content(self):
        def opener(request, timeout):
            return FakeResponse({
                "choices": [{"finish_reason": "length", "message": {"content": "private draft"}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 100},
            })

        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-secret-value"}):
            with self.assertRaises(ParseError) as context:
                DeepSeekClient(opener=opener).complete("Return JSON", "Hello", 100)
        self.assertEqual(context.exception.usage, {"prompt_tokens": 12, "completion_tokens": 100})
        self.assertNotIn("private draft", str(context.exception))

    def test_truncated_transport_is_sanitized(self):
        def opener(request, timeout):
            raise IncompleteRead(b"private partial response")

        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-secret-value"}):
            with self.assertRaisesRegex(ModelTransportError, "model response interrupted") as context:
                DeepSeekClient(opener=opener).complete("Return JSON", "Hello", 100)
        self.assertNotIn("private partial response", str(context.exception))

    def test_http_status_is_reported_without_response_body(self):
        def opener(request, timeout):
            raise HTTPError("https://api.deepseek.com", 402, "private payment message", {}, None)

        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-secret-value"}):
            with self.assertRaises(ModelTransportError) as context:
                DeepSeekClient(opener=opener).complete("Return JSON", "Hello", 100)
        self.assertEqual(context.exception.status, 402)
        self.assertNotIn("private payment message", str(context.exception))


if __name__ == "__main__":
    unittest.main()
