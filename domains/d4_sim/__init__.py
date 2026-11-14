"""Deterministic synthetic topic domain for protocol tests (AC-17–19)."""

import asyncio
import hashlib
import json
import random
from decimal import Decimal

from intentlog.domain import Material, ParseError, RawOutput, ValidationError


class D4Sim:
    name = "d4_sim"
    worker_model = "simulated"
    judge_model = "simulated"
    worker_prompt_version = "d4-v1"
    judge_prompt_version = "d4-v1"
    proposal_prompt_version = "d4-proposal-v1"
    reviser_prompt_version = "d4-reviser-v1"
    arbiter_prompt_version = "d4-arbiter-v1"
    expansion_prompt_version = "d4-expansion-v1"
    drift_prompt_version = "d4-drift-v1"

    def __init__(self, m, p, q, seed, script=None):
        if m < 1 or not 0 <= p <= 1 or not 0 <= q <= 1:
            raise ValueError("invalid D4 parameters")
        self.m = m
        self.p = p
        self.q = q
        self.rng = random.Random(seed)
        self.script = script
        self.calls = 0
        self.active = 0
        self.max_active = 0

    def load_material(self):
        units = [{"topic_id": index} for index in range(self.m)]
        encoded = json.dumps(units, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return Material(id="d4-m{}".format(self.m), hash=hashlib.sha256(encoded).hexdigest(), units=units)

    def intent_key(self, intent):
        return intent["topic_id"]

    def build_input(self, material, projection_intents, variant):
        return {"material": material, "projection_intents": projection_intents, "variant": variant}

    async def generate(self, worker_input):
        if self.script is not None:
            intent_id, item_id = self.script[self.calls]
        else:
            visible = {intent["topic_id"] for intent in worker_input["projection_intents"]}
            unseen = [topic for topic in range(self.m) if topic not in visible]
            choices = unseen if self.rng.random() < self.p and unseen else list(range(self.m))
            intent_id = self.rng.choice(choices)
            item_id = intent_id
            if self.m > 1 and self.rng.random() < self.q:
                item_id = self.rng.choice([topic for topic in range(self.m) if topic != intent_id])
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0)
            return RawOutput(
                content={"intent": {"topic_id": intent_id}, "item": {"topic_id": item_id}},
                usage={"prompt_tokens": 0, "completion_tokens": 0},
                latency_s=0.0,
            )
        finally:
            self.active -= 1

    def parse(self, raw):
        return raw.content["intent"], raw.content["item"]

    def validate(self, intent, item, material):
        for value in (intent.get("topic_id"), item.get("topic_id")):
            if not isinstance(value, int) or value < 0 or value >= len(material.units):
                raise ValidationError("invalid topic id")

    async def judge_items(self, items):
        groups = {}
        for entry in items:
            groups.setdefault(entry["item"]["topic_id"], []).append(entry["seq"])
        ordered = [sorted(group) for _, group in sorted(groups.items())]
        return {"pass1": ordered, "pass2": ordered, "groups": ordered, "usage": {"prompt_tokens": 0, "completion_tokens": 0}}

    async def judge_intents(self, pairs):
        results = {}
        for pair in pairs:
            key = "{}:{}".format(pair["first_seq"], pair["later_seq"])
            results[key] = pair["first_intent"]["topic_id"] == pair["later_intent"]["topic_id"]
        return {"pairs": results, "usage": {"prompt_tokens": 0, "completion_tokens": 0}}

    def estimate_cost(self, n, material, variant="C1"):
        return Decimal("0")

    async def propose(self, material, projection, worker_id, attempt, rejected):
        visible = {entry["intent"]["topic_id"] for entry in projection}
        forbidden = visible | {entry["intent"]["topic_id"] for entry in rejected}
        unseen = [topic for topic in range(self.m) if topic not in forbidden]
        choices = unseen if self.rng.random() < self.p and unseen else list(range(self.m))
        topic_id = self.rng.choice(choices)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0)
            return RawOutput({"intent": {"topic_id": topic_id}},
                             {"prompt_tokens": 0, "completion_tokens": 0}, 0.0)
        finally:
            self.active -= 1

    async def revise(self, material, projection, original_intent, rejected,
                     worker_id, attempt, based_on_seq):
        forbidden = {entry["intent"]["topic_id"] for entry in projection}
        forbidden.update(entry["intent"]["topic_id"] for entry in rejected)
        choices = [topic for topic in range(self.m) if topic not in forbidden]
        topic_id = self.rng.choice(choices if choices else list(range(self.m)))
        await asyncio.sleep(0)
        return RawOutput({"intent": {"topic_id": topic_id}},
                         {"prompt_tokens": 0, "completion_tokens": 0}, 0.0)

    def parse_proposal(self, raw):
        try:
            return raw.content["intent"]
        except (TypeError, KeyError) as error:
            raise ParseError("invalid D4 proposal") from error

    def validate_proposal(self, intent, material):
        topic_id = intent.get("topic_id")
        if type(topic_id) is not int or not 0 <= topic_id < len(material.units):
            raise ValidationError("invalid topic id")

    async def arbitrate(self, proposal, accepted):
        await asyncio.sleep(0)
        matches = [entry["seq"] for entry in accepted
                   if entry["intent"]["topic_id"] == proposal["topic_id"]]
        return {"verdict": "same" if matches else "different", "matched_seqs": matches,
                "usage": {"prompt_tokens": 0, "completion_tokens": 0}}

    async def expand(self, material, intent, accepted_seq, worker_id):
        item_id = intent["topic_id"]
        if self.m > 1 and self.rng.random() < self.q:
            item_id = self.rng.choice([topic for topic in range(self.m) if topic != item_id])
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0)
            return RawOutput({"item": {"topic_id": item_id}},
                             {"prompt_tokens": 0, "completion_tokens": 0}, 0.0)
        finally:
            self.active -= 1

    def parse_expansion(self, raw):
        try:
            return raw.content["item"]
        except (TypeError, KeyError) as error:
            raise ParseError("invalid D4 expansion") from error

    def validate_expansion(self, intent, item, material):
        topic_id = item.get("topic_id")
        if type(topic_id) is not int or not 0 <= topic_id < len(material.units):
            raise ValidationError("invalid topic id")

    async def judge_drift(self, items):
        return {"by_seq": {str(entry["seq"]): entry["intent"]["topic_id"] != entry["item"]["topic_id"]
                           for entry in items},
                "usage": {"prompt_tokens": 0, "completion_tokens": 0}}
