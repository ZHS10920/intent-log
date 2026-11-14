"""Minimal DeepSeek chat transport; raw replies and API keys stay in memory."""

import json
import os
import time
from http.client import IncompleteRead
from urllib import request
from urllib.error import HTTPError

from intentlog.domain import ModelResponseError, ModelTransportError, RawOutput


class DeepSeekClient:
    def __init__(self, opener=None, timeout_s=90):
        self.opener = opener or request.urlopen
        self.timeout_s = timeout_s

    def complete(self, system_prompt, user_prompt, max_tokens):
        key = os.environ.get("DEEPSEEK_API_KEY")
        if not key:
            raise RuntimeError("DEEPSEEK_API_KEY is not configured")
        body = {
            "model": "deepseek-flash",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "thinking": {"type": "disabled"},
            "temperature": 0,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        outgoing = request.Request(
            "https://api.deepseek.com/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            method="POST",
        )
        started = time.monotonic()
        try:
            with self.opener(outgoing, timeout=self.timeout_s) as response:
                payload = json.loads(response.read())
        except HTTPError as error:
            raise ModelTransportError("model HTTP {}".format(error.code), status=error.code) from None
        except IncompleteRead:
            raise ModelTransportError("model response interrupted") from None
        except (OSError, ValueError):
            raise ModelTransportError("model request failed") from None
        elapsed = time.monotonic() - started
        try:
            usage = {
                "prompt_tokens": int(payload["usage"]["prompt_tokens"]),
                "completion_tokens": int(payload["usage"]["completion_tokens"]),
            }
        except (KeyError, TypeError, ValueError):
            usage = None
        try:
            choice = payload["choices"][0]
            if choice["finish_reason"] != "stop":
                raise ValueError("response incomplete")
            content = choice["message"]["content"]
            if not isinstance(content, str):
                raise TypeError("missing content")
            if usage is None:
                raise ValueError("missing usage")
        except (KeyError, IndexError, TypeError, ValueError):
            raise ModelResponseError("invalid model response envelope", usage=usage) from None
        return RawOutput(content=content, usage=usage, latency_s=elapsed)
