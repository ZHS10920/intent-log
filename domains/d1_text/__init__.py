"""Public-text question domain for spec 001."""

import asyncio
import hashlib
import json
from pathlib import Path
import random
import re

from intentlog.domain import Material, ParseError, ValidationError
from intentlog.budget import Pricing, WORKER_MAX_TOKENS, ITEM_JUDGE_MAX_TOKENS, INTENT_JUDGE_MAX_TOKENS, estimate_run_cost
from intentlog.log import canonical_json


QUESTION_TYPES = frozenset(("recall", "inference", "vocabulary", "sequence", "cause_effect"))
DEFAULT_MATERIAL = Path(__file__).parent / "material" / "chapter1.json"


class D1Text:
    name = "d1_text"
    worker_model = "deepseek-flash"
    judge_model = "deepseek-flash"
    worker_prompt_version = "d1-worker-v3"
    judge_prompt_version = "d1-judge-v4"
    proposal_prompt_version = "d1-proposal-v2"
    reviser_prompt_version = "d1-reviser-v1"
    arbiter_prompt_version = "d1-arbiter-v1"
    expansion_prompt_version = "d1-expansion-v1"
    drift_prompt_version = "d1-drift-v1"

    def __init__(self, client=None, material_path=DEFAULT_MATERIAL, pricing=None):
        self.client = client
        self.material_path = Path(material_path)
        self.material_metadata = None
        self.pricing = pricing or Pricing()

    def load_material(self):
        metadata = json.loads(self.material_path.read_text(encoding="utf-8"))
        units = metadata["paragraphs"]
        if [unit["number"] for unit in units] != list(range(1, len(units) + 1)):
            raise ValueError("paragraph numbers must be contiguous from 1")
        words = sum(len(re.findall(r"\b[\w]+(?:[’'-][\w]+)*\b", unit["text"])) for unit in units)
        if not 2000 <= words <= 3000 or words != metadata["word_count"]:
            raise ValueError("material word count violates AC-20")
        text = "\n".join("[{}] {}".format(unit["number"], unit["text"]) for unit in units)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if digest != metadata["content_sha256"]:
            raise ValueError("material hash mismatch")
        if not metadata.get("source_url") or not metadata.get("rights_note"):
            raise ValueError("material attribution missing")
        self.material_metadata = metadata
        return Material(id=metadata["id"], hash=digest, units=units)

    def intent_key(self, intent):
        return (intent["anchor"], intent["question_type"])

    def build_input(self, material, projection_intents, variant):
        text = "\n".join("[{}] {}".format(unit["number"], unit["text"]) for unit in material.units)
        return {"material_text": text, "projection_intents": projection_intents, "variant": variant}

    def parse(self, raw):
        try:
            data = json.loads(raw.content)
            intent, item = data["intent"], data["item"]
            if not isinstance(intent, dict) or not isinstance(item, dict):
                raise TypeError("intent and item must be objects")
            anchor = intent.get("anchor")
            if isinstance(anchor, str) and re.fullmatch(r"[1-9][0-9]{0,5}", anchor):
                intent = dict(intent)
                intent["anchor"] = int(anchor)
            return intent, item
        except (ValueError, TypeError, KeyError) as error:
            raise ParseError("invalid worker JSON") from error

    def validate(self, intent, item, material):
        anchor = intent.get("anchor")
        if type(anchor) is not int or not 1 <= anchor <= len(material.units):
            raise ValidationError("anchor out of range")
        if intent.get("question_type") not in QUESTION_TYPES:
            raise ValidationError("invalid question type")
        for value in (intent.get("target"), item.get("stem"), item.get("answer")):
            if not isinstance(value, str) or not value.strip():
                raise ValidationError("required text is blank")

    async def generate(self, worker_input):
        instructions = (
            "Return JSON only with exactly two top-level keys: \"intent\" and \"item\". "
            "Use nested intent {anchor, question_type, target} and item {stem, answer}. "
            "Example shape: {\"intent\": {\"anchor\": 1, \"question_type\": \"recall\", "
            "\"target\": \"...\"}, \"item\": {\"stem\": \"...\", \"answer\": \"...\"}}. "
            "Write one short-answer reading-comprehension question based only on the supplied passage. "
            "Use anchor as the relevant paragraph number, as a JSON integer (e.g. 1, never \"1\"). "
            "Allowed question_type: "
            "recall, inference, vocabulary, sequence, cause_effect. "
            "Do not use outside knowledge; this is a historical passage."
        )
        user = worker_input["material_text"]
        if worker_input["variant"] == "C1" and worker_input["projection_intents"]:
            visible = ["{} · {} · {}".format(intent["anchor"], intent["question_type"], intent["target"])
                       for intent in worker_input["projection_intents"]]
            user += "\n\nExisting intents: avoid these facts or skills:\n" + "\n".join(visible)
        return await asyncio.to_thread(self.client.complete, instructions, user, WORKER_MAX_TOKENS)

    async def judge_items(self, items):
        if not items:
            empty_usage = {"prompt_tokens": 0, "completion_tokens": 0}
            return {"pass1": [], "pass2": [], "groups": [], "usage": empty_usage}
        compact = [{"seq": entry["seq"], "stem": entry["item"]["stem"], "answer": entry["item"]["answer"]} for entry in items]
        order2 = list(compact)
        seed = int.from_bytes(hashlib.sha256(canonical_json(compact).encode("utf-8")).digest()[:8], "big")
        random.Random(seed).shuffle(order2)
        if order2 == compact and len(order2) > 1:
            order2 = order2[1:] + order2[:1]
        allowed = {entry["seq"] for entry in compact}
        instructions = (
            "Return JSON only: {\"groups\": [[seq, ...], ...]}. Group questions asking the same fact or skill "
            "according to the passage, not merely sharing a topic. "
            "Every input seq must appear in exactly one group; include singleton groups for unique questions. "
            "Before returning, verify that the output seq set equals the input seq set. "
            "Do not use outside knowledge. Required seq IDs to include exactly once: "
            + json.dumps(sorted(allowed)) + ". Before finalizing, compare your answer against this list "
            "and add any missing ID as a singleton group."
        )
        usages = []

        async def one_pass(order):
            for attempt in range(2):
                prompt = instructions
                if attempt:
                    prompt += (" The previous output was an invalid partition. Rebuild the groups from "
                               "the input; each required seq must appear exactly once, with no unknown IDs.")
                raw = await asyncio.to_thread(self.client.complete, prompt,
                                              canonical_json(order), ITEM_JUDGE_MAX_TOKENS)
                usages.append(raw.usage)
                try:
                    return _parse_groups(raw.content, allowed)
                except ValueError:
                    if attempt:
                        raise

        first = await one_pass(compact)
        second = await one_pass(order2)
        common = _group_pairs(first) & _group_pairs(second)
        groups = _components(common)
        return {"pass1": first, "pass2": second, "groups": groups,
                "usage": _sum_usage(*usages)}

    async def judge_intents(self, pairs):
        if not pairs:
            return {"pairs": {}, "usage": {"prompt_tokens": 0, "completion_tokens": 0}}
        instructions = (
            "Return JSON only: {\"pairs\": [{\"first_seq\": integer, \"later_seq\": integer, \"same\": boolean}, ...]}. "
            "For each given pair, decide whether the two declared intents target the same fact or skill in the passage. "
            "Answer every pair exactly once."
        )
        raw = await asyncio.to_thread(self.client.complete, instructions, canonical_json(pairs), INTENT_JUDGE_MAX_TOKENS)
        try:
            rows = json.loads(raw.content)["pairs"]
            result = {}
            for row in rows:
                key = "{}:{}".format(row["first_seq"], row["later_seq"])
                if key in result or type(row["same"]) is not bool:
                    raise ValueError("invalid intent pair")
                result[key] = row["same"]
            expected = {"{}:{}".format(pair["first_seq"], pair["later_seq"]) for pair in pairs}
            if set(result) != expected:
                raise ValueError("missing or extra intent pairs")
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("invalid intent judge output") from error
        return {"pairs": result, "usage": raw.usage}

    def estimate_cost(self, n, material, variant="C1"):
        text = self.build_input(material, [], variant)["material_text"]
        return estimate_run_cost(text, n, variant, pricing=self.pricing)

    async def propose(self, material, projection, worker_id, attempt, rejected):
        instructions = (
            "Return JSON only: {\"intent\": {\"anchor\": integer, \"question_type\": string, \"target\": string}}. "
            "Propose one short-answer reading-comprehension question's specific fact or skill, "
            "without writing the question or answer. Use only the passage. "
            "Anchor is a passage paragraph number as a JSON integer. "
            "Allowed question_type: recall, inference, vocabulary, sequence, cause_effect. "
            "Target must name the exact fact or skill that a student would need to answer. "
            "Avoid facts or skills already represented by accepted intents. "
            "If a prior proposal in this slot was rejected, choose a different paragraph and a genuinely "
            "different target when possible; changing only the wording does not resolve a duplicate."
        )
        user = self.build_input(material, [], "C1")["material_text"]
        if projection:
            user += "\n\nAccepted intents:\n" + canonical_json(projection)
        if rejected:
            user += "\n\nRejected proposals for this slot; do not repeat them:\n" + canonical_json(rejected)
        return await asyncio.to_thread(self.client.complete, instructions, user, 150)

    async def revise(self, material, projection, original_intent, rejected,
                     worker_id, attempt, based_on_seq):
        instructions = (
            "Return JSON only: {\"intent\": {\"anchor\": integer, \"question_type\": string, \"target\": string}}. "
            "Revise a rejected reading-comprehension intent to target a different core fact or skill "
            "from the passage. Do not write a question or answer. "
            "Use anchor as a passage paragraph number and one question_type from recall, inference, "
            "vocabulary, sequence, cause_effect. Name the exact fact or skill in target. "
            "Read the accepted intents and this slot's rejected history. Avoid a paraphrase of any of them; "
            "choose a different paragraph when possible. Do not use outside knowledge."
        )
        user = self.build_input(material, [], "C1")["material_text"]
        user += "\n\nRevision context:\n" + canonical_json({
            "based_on_seq": based_on_seq,
            "original_proposal": original_intent,
            "accepted_intents": projection,
            "rejected_history": rejected,
        })
        return await asyncio.to_thread(self.client.complete, instructions, user, 150)

    def parse_proposal(self, raw):
        try:
            data = json.loads(raw.content)
            intent = data["intent"]
            if not isinstance(intent, dict):
                raise TypeError("intent must be an object")
            anchor = intent.get("anchor")
            if isinstance(anchor, str) and re.fullmatch(r"[1-9][0-9]{0,5}", anchor):
                intent = dict(intent)
                intent["anchor"] = int(anchor)
            return intent
        except (ValueError, TypeError, KeyError) as error:
            raise ParseError("invalid proposal JSON") from error

    def validate_proposal(self, intent, material):
        anchor = intent.get("anchor")
        if type(anchor) is not int or not 1 <= anchor <= len(material.units):
            raise ValidationError("anchor out of range")
        if intent.get("question_type") not in QUESTION_TYPES:
            raise ValidationError("invalid question type")
        target = intent.get("target")
        if not isinstance(target, str) or not target.strip():
            raise ValidationError("target is blank")

    async def arbitrate(self, proposal, accepted):
        if not accepted:
            return {"verdict": "different", "matched_seqs": [],
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0}}
        instructions = (
            "Return JSON only: {\"verdict\": \"same\"|\"partial\"|\"different\", "
            "\"matched_seqs\": [integer, ...]}. Compare the proposed target with every accepted target "
            "using only the passage. same means the same core fact or skill would answer both. "
            "partial means overlapping required facts but distinct core answers. different means no substantive "
            "overlap. Use anchor and question_type as clues only; matching keys do not decide. "
            "If any accepted intent is same, verdict must be same; otherwise use partial if any partial overlap. "
            "List seq IDs for all same or partial matches; use [] only for different."
        )
        compact = {"proposal": proposal, "accepted": accepted}
        raw = await asyncio.to_thread(self.client.complete, instructions, canonical_json(compact), 200)
        try:
            data = json.loads(raw.content)
            verdict, matches = data["verdict"], data["matched_seqs"]
            allowed = {entry["seq"] for entry in accepted}
            if verdict not in ("same", "partial", "different") or not isinstance(matches, list):
                raise ValueError("invalid verdict")
            if len(set(matches)) != len(matches) or any(type(seq) is not int or seq not in allowed for seq in matches):
                raise ValueError("invalid match seq")
            if (verdict == "different") != (len(matches) == 0):
                raise ValueError("verdict and matches disagree")
        except (ValueError, TypeError, KeyError) as error:
            raise ValidationError("invalid arbiter response") from error
        return {"verdict": verdict, "matched_seqs": matches, "usage": raw.usage}

    async def expand(self, material, intent, accepted_seq, worker_id):
        instructions = (
            "Return JSON only: {\"item\": {\"stem\": string, \"answer\": string}}. "
            "Write one short-answer reading-comprehension question based only on the supplied passage. "
            "Follow the accepted intent exactly; do not change its core fact or skill. "
            "Do not use outside knowledge."
        )
        user = self.build_input(material, [], "C1")["material_text"]
        user += "\n\nAccepted intent (seq {}):\n{}".format(accepted_seq, canonical_json(intent))
        return await asyncio.to_thread(self.client.complete, instructions, user, WORKER_MAX_TOKENS)

    def parse_expansion(self, raw):
        try:
            item = json.loads(raw.content)["item"]
            if not isinstance(item, dict):
                raise TypeError("item must be an object")
            return item
        except (ValueError, TypeError, KeyError) as error:
            raise ParseError("invalid expansion JSON") from error

    def validate_expansion(self, intent, item, material):
        for value in (item.get("stem"), item.get("answer")):
            if not isinstance(value, str) or not value.strip():
                raise ValidationError("required item text is blank")

    async def judge_drift(self, items):
        if not items:
            return {"by_seq": {}, "usage": {"prompt_tokens": 0, "completion_tokens": 0}}
        compact = [{"seq": entry["seq"], "intent": entry["intent"], "item": entry["item"]}
                   for entry in items]
        allowed = {entry["seq"] for entry in items}
        instructions = (
            "Return JSON only: {\"by_seq\": [{\"seq\": integer, \"drift\": boolean}, ...]}. "
            "For each question, decide whether the finished stem and answer changed the core fact or skill "
            "declared in its accepted intent. Include every seq exactly once. "
            "Required seq IDs: " + json.dumps(sorted(allowed)) + "."
        )
        raw = await asyncio.to_thread(self.client.complete, instructions, canonical_json(compact), 1600)
        try:
            rows = json.loads(raw.content)["by_seq"]
            result = {}
            for row in rows:
                seq, drift = row["seq"], row["drift"]
                if type(seq) is not int or seq not in allowed or seq in result or type(drift) is not bool:
                    raise ValueError("invalid drift row")
                result[seq] = drift
            if set(result) != allowed:
                raise ValueError("missing drift row")
        except (ValueError, TypeError, KeyError) as error:
            raise ValidationError("invalid drift judge response") from error
        return {"by_seq": {str(seq): result[seq] for seq in sorted(result)}, "usage": raw.usage}


def _sum_usage(*usages):
    return {key: sum(int(usage.get(key, 0)) for usage in usages)
            for key in ("prompt_tokens", "completion_tokens")}


def _parse_groups(content, allowed):
    try:
        groups = json.loads(content)["groups"]
        if not isinstance(groups, list):
            raise ValueError("groups must be a list")
        seen = set()
        result = []
        for group in groups:
            if not isinstance(group, list) or not group:
                raise ValueError("empty group")
            members = sorted(group)
            if len(set(members)) != len(members) or any(type(seq) is not int or seq not in allowed or seq in seen for seq in members):
                raise ValueError("overlapping or unknown seq")
            seen.update(members)
            result.append(members)
        if seen != allowed:
            raise ValueError("missing seq")
        return sorted(result, key=lambda group: group[0])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("invalid item judge output") from error


def _group_pairs(groups):
    return {(group[i], group[j]) for group in groups for i in range(len(group)) for j in range(i + 1, len(group))}


def _components(pairs):
    remaining = set(pairs)
    result = []
    while remaining:
        nodes = set(remaining.pop())
        changed = True
        while changed:
            touching = {pair for pair in remaining if nodes.intersection(pair)}
            changed = bool(touching)
            for pair in touching:
                nodes.update(pair)
            remaining -= touching
        result.append(sorted(nodes))
    return sorted(result, key=lambda group: group[0])
