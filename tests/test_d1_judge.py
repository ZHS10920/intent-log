"""AC-22 and AC-23: fake-client worker and two-layer judging."""

import asyncio
import json
import unittest

from domains.d1_text import D1Text
from intentlog.classify import classify
from intentlog.coordinator import run_once
from intentlog.domain import RawOutput
from intentlog.log import EventLog


class FakeClient:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def complete(self, system_prompt, user_prompt, max_tokens):
        self.calls.append((system_prompt, user_prompt, max_tokens))
        reply = next(self.replies)
        return RawOutput(content=json.dumps(reply), usage={"prompt_tokens": 10, "completion_tokens": 5}, latency_s=0.1)


class D1JudgeTests(unittest.TestCase):
    def test_fake_model_runs_through_full_harness(self):
        class IntegrationClient:
            def complete(self, system_prompt, user_prompt, max_tokens):
                if "item {stem, answer}" in system_prompt:
                    data = {"intent": {"anchor": 1, "question_type": "recall", "target": "solar system definition"},
                            "item": {"stem": "What does the passage call the Solar System?", "answer": "The Sun and dependent bodies."}}
                elif '"groups"' in system_prompt:
                    data = {"groups": [[entry["seq"] for entry in json.loads(user_prompt)]]}
                else:
                    data = {"pairs": [{"first_seq": pair["first_seq"], "later_seq": pair["later_seq"], "same": True}
                                      for pair in json.loads(user_prompt)]}
                return RawOutput(content=json.dumps(data), usage={"prompt_tokens": 10, "completion_tokens": 5}, latency_s=0)

        log = EventLog(":memory:", clock=lambda: 0.0)
        domain = D1Text(client=IntegrationClient())
        events = asyncio.run(run_once(log, domain, run_id="fake-d1", n=2, k=1, variant="C1"))
        cases, row = classify(events)
        self.assertEqual(row["committed"], 2)
        self.assertEqual(row["SEEN_VIOLATED"], 1)
        self.assertEqual(cases[0]["intent_conflict"], True)

    def test_worker_input_has_negative_projection_only_for_c1(self):
        answer = {"intent": {"anchor": 2, "question_type": "recall", "target": "planet categories"},
                  "item": {"stem": "What categories are named?", "answer": "Primary and secondary."}}
        client = FakeClient([answer, answer])
        domain = D1Text(client=client)
        material = domain.load_material()
        projection = [{"anchor": 1, "question_type": "recall", "target": "the Sun"}]
        raw_c1 = asyncio.run(domain.generate(domain.build_input(material, projection, "C1")))
        raw_c0 = asyncio.run(domain.generate(domain.build_input(material, [], "C0")))
        self.assertEqual(domain.parse(raw_c1), domain.parse(raw_c0))
        self.assertIn("the Sun", client.calls[0][1])
        self.assertIn("avoid", client.calls[0][1].lower())
        self.assertNotIn("Existing intents:", client.calls[1][1])
        self.assertIn("JSON integer", client.calls[1][0])
        self.assertIn('exactly two top-level keys: "intent" and "item"', client.calls[1][0])
        self.assertIn('"intent": {"anchor": 1, "question_type": "recall", "target": "..."}', client.calls[1][0])
        self.assertEqual(domain.worker_prompt_version, "d1-worker-v3")

    def test_two_pass_item_intersection_and_one_intent_call(self):
        replies = [
            {"groups": [[1, 2, 3]]},
            {"groups": [[1, 2], [3]]},
            {"pairs": [{"first_seq": 1, "later_seq": 2, "same": False}]},
        ]
        client = FakeClient(replies)
        domain = D1Text(client=client)
        items = [
            {"seq": i, "intent": {"anchor": i, "question_type": "recall", "target": str(i)},
             "item": {"stem": "Question {}".format(i), "answer": "Answer {}".format(i)}}
            for i in (1, 2, 3)
        ]
        judged = asyncio.run(domain.judge_items(items))
        self.assertIn("Every input seq must appear in exactly one group", client.calls[0][0])
        self.assertIn("verify that the output seq set equals the input seq set", client.calls[0][0])
        self.assertIn("Required seq IDs to include exactly once: [1, 2, 3]", client.calls[0][0])
        self.assertIn("Required seq IDs to include exactly once: [1, 2, 3]", client.calls[1][0])
        self.assertEqual(domain.judge_prompt_version, "d1-judge-v4")
        self.assertEqual(judged["pass1"], [[1, 2, 3]])
        self.assertEqual(judged["pass2"], [[1, 2], [3]])
        self.assertEqual(judged["groups"], [[1, 2]])
        self.assertEqual(len(client.calls), 2)
        self.assertNotEqual(client.calls[0][1], client.calls[1][1])
        pairs = [{"first_seq": 1, "later_seq": 2,
                  "first_intent": items[0]["intent"], "later_intent": items[1]["intent"]}]
        intent_result = asyncio.run(domain.judge_intents(pairs))
        self.assertEqual(intent_result["pairs"], {"1:2": False})
        self.assertEqual(len(client.calls), 3)

    def test_reject_invalid_judge_partition(self):
        client = FakeClient([{"groups": [[1, 2], [2, 3]]},
                             {"groups": [[1, 2], [2, 3]]}])
        domain = D1Text(client=client)
        items = [{"seq": i, "item": {"stem": str(i), "answer": str(i)}} for i in (1, 2, 3)]
        with self.assertRaises(ValueError):
            asyncio.run(domain.judge_items(items))

    def test_invalid_partition_retries_once_and_counts_both_calls(self):
        client = FakeClient([
            {"groups": [[1, 2], [2, 3]]},
            {"groups": [[1, 2], [3]]},
            {"groups": [[1], [2], [3]]},
        ])
        domain = D1Text(client=client)
        items = [{"seq": i, "item": {"stem": str(i), "answer": str(i)}} for i in (1, 2, 3)]
        result = asyncio.run(domain.judge_items(items))
        self.assertEqual(len(client.calls), 3)
        self.assertIn("invalid partition", client.calls[1][0].lower())
        self.assertEqual(result["usage"], {"prompt_tokens": 30, "completion_tokens": 15})
        self.assertEqual(result["pass1"], [[1, 2], [3]])
        self.assertEqual(result["pass2"], [[1], [2], [3]])
        self.assertEqual(result["groups"], [])


if __name__ == "__main__":
    unittest.main()
