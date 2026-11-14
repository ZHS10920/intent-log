"""AC-20 and AC-21: fixed public-domain reading passage and output validation."""

import hashlib
import json
import unittest

from domains.d1_text import D1Text
from intentlog.domain import ParseError, RawOutput, ValidationError


class D1MaterialTests(unittest.TestCase):
    def setUp(self):
        self.domain = D1Text(client=None)
        self.material = self.domain.load_material()

    def test_material_source_paragraphs_length_and_hash(self):
        metadata = self.domain.material_metadata
        self.assertEqual(metadata["id"], self.material.id)
        self.assertTrue(metadata["source_url"].startswith("https://www.gutenberg.org/"))
        self.assertTrue(metadata["rights_note"])
        self.assertEqual(len(self.material.units), 23)
        self.assertEqual([unit["number"] for unit in self.material.units], list(range(1, 24)))
        self.assertTrue(2000 <= metadata["word_count"] <= 3000)
        text = "\n".join("[{}] {}".format(unit["number"], unit["text"]) for unit in self.material.units)
        self.assertEqual(hashlib.sha256(text.encode("utf-8")).hexdigest(), self.material.hash)

    def test_parse_and_validate_item(self):
        content = {"intent": {"anchor": 1, "question_type": "recall", "target": "definition of primary planet"},
                   "item": {"stem": "According to the text, what is a primary planet?", "answer": "One that circles the Sun directly."}}
        raw = RawOutput(content=json.dumps(content), usage={}, latency_s=0)
        intent, item = self.domain.parse(raw)
        self.domain.validate(intent, item, self.material)
        self.assertEqual(self.domain.intent_key(intent), (1, "recall"))
        for broken in (
            ({**intent, "anchor": 0}, item),
            ({**intent, "question_type": "multiple_choice"}, item),
            ({**intent, "target": "  "}, item),
            (intent, {**item, "answer": ""}),
        ):
            with self.assertRaises(ValidationError):
                self.domain.validate(*broken, self.material)
        with self.assertRaises(ParseError):
            self.domain.parse(RawOutput(content="not json", usage={}, latency_s=0))

    def test_digit_string_anchor_is_canonicalized_to_paragraph_number(self):
        content = {"intent": {"anchor": "1", "question_type": "recall", "target": "solar system"},
                   "item": {"stem": "What is the Solar System?", "answer": "The Sun and its dependent bodies."}}
        intent, item = self.domain.parse(RawOutput(json.dumps(content), {}, 0))
        self.assertEqual(intent["anchor"], 1)
        self.domain.validate(intent, item, self.material)
        content["intent"]["anchor"] = "paragraph 1"
        bad_intent, bad_item = self.domain.parse(RawOutput(json.dumps(content), {}, 0))
        with self.assertRaises(ValidationError):
            self.domain.validate(bad_intent, bad_item, self.material)


if __name__ == "__main__":
    unittest.main()
