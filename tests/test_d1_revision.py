"""Spec 004 AC-01, AC-04: revision prompt and structured output boundary."""

import asyncio
import json
import unittest

from domains.d1_text import D1Text
from intentlog.domain import RawOutput


class CaptureClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def complete(self, system, user, max_tokens):
        self.calls.append((system, user, max_tokens))
        return RawOutput(json.dumps(self.response),
                         {"prompt_tokens": 17, "completion_tokens": 8}, 0.0)


class D1RevisionTests(unittest.TestCase):
    def test_reviser_sees_current_state_original_and_rejection_history(self):
        client = CaptureClient({"intent": {"anchor": 8, "question_type": "inference",
                                            "target": "a specific new fact"}})
        domain = D1Text(client=client)
        original = {"anchor": 1, "question_type": "recall", "target": "old target"}
        accepted = [{"seq": 7, "intent": original}]
        rejected = [{"intent": original, "reason": "same", "matched_seqs": [7]}]
        raw = asyncio.run(domain.revise(domain.load_material(), accepted, original,
                                        rejected, "3", 2, 15))
        intent = domain.parse_proposal(raw)
        domain.validate_proposal(intent, domain.load_material())
        self.assertEqual(intent["target"], "a specific new fact")
        self.assertEqual(len(client.calls), 1)
        system, user, max_tokens = client.calls[0]
        self.assertEqual(max_tokens, 150)
        self.assertIn("old target", user)
        self.assertIn('"based_on_seq":15', user)
        self.assertIn('"matched_seqs":[7]', user)
        self.assertIn("different core fact", system.lower())
        self.assertNotIn("write the question", system.lower())


if __name__ == "__main__":
    unittest.main()
