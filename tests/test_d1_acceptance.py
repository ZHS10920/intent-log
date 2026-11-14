"""Spec 003 AC-02–05: D1 stage prompts and semantic response contracts."""

import asyncio
import json
import unittest

from domains.d1_text import D1Text
from intentlog.domain import RawOutput, ValidationError


class QueueClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def complete(self, system, user, max_tokens):
        self.calls.append((system, user, max_tokens))
        return RawOutput(json.dumps(self.responses.pop(0)),
                         {"prompt_tokens": 10, "completion_tokens": 5}, 0.0)


class D1AcceptanceTests(unittest.TestCase):
    def test_proposal_arbitration_expansion_and_drift_contracts(self):
        client = QueueClient([
            {"intent": {"anchor": 1, "question_type": "recall", "target": "first fact"}},
            {"verdict": "partial", "matched_seqs": [7]},
            {"item": {"stem": "What happened?", "answer": "An event."}},
            {"by_seq": [{"seq": 12, "drift": False}]},
        ])
        domain = D1Text(client=client)
        material = domain.load_material()
        raw = asyncio.run(domain.propose(material, [], "0", 1, []))
        intent = domain.parse_proposal(raw)
        domain.validate_proposal(intent, material)
        accepted = [{"seq": 7, "intent": {"anchor": 1, "question_type": "inference", "target": "related fact"}}]
        decision = asyncio.run(domain.arbitrate(intent, accepted))
        self.assertEqual(decision["verdict"], "partial")
        self.assertEqual(decision["matched_seqs"], [7])
        item_raw = asyncio.run(domain.expand(material, intent, 8, "0"))
        item = domain.parse_expansion(item_raw)
        domain.validate_expansion(intent, item, material)
        drift = asyncio.run(domain.judge_drift([{"seq": 12, "intent": intent, "item": item}]))
        self.assertEqual(drift["by_seq"], {"12": False})
        self.assertEqual(len(client.calls), 4)
        self.assertIn("accepted intent", client.calls[2][1].lower())
        self.assertNotIn("item", client.calls[0][0].lower())

    def test_retry_prompt_names_rejected_intent_and_requires_new_paragraph(self):
        client = QueueClient([{"intent": {"anchor": 2, "question_type": "recall", "target": "different fact"}}])
        domain = D1Text(client=client)
        asyncio.run(domain.propose(domain.load_material(), [], "3", 2,
                                   [{"intent": {"anchor": 1, "question_type": "recall",
                                                "target": "old fact"}, "reason": "same"}]))
        self.assertIn("old fact", client.calls[0][1])
        self.assertIn("different paragraph", client.calls[0][0].lower())

    def test_invalid_arbiter_match_and_drift_coverage_fail_closed(self):
        client = QueueClient([
            {"verdict": "same", "matched_seqs": [99]},
            {"by_seq": []},
        ])
        domain = D1Text(client=client)
        intent = {"anchor": 1, "question_type": "recall", "target": "first fact"}
        accepted = [{"seq": 7, "intent": intent}]
        with self.assertRaises(ValidationError):
            asyncio.run(domain.arbitrate(intent, accepted))
        with self.assertRaises(ValidationError):
            asyncio.run(domain.judge_drift([{"seq": 12, "intent": intent,
                                             "item": {"stem": "Q", "answer": "A"}}]))


if __name__ == "__main__":
    unittest.main()
