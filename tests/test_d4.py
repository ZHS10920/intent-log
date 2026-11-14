"""AC-17 and AC-18: one domain contract and deterministic simulation."""

import asyncio
import unittest

from domains.d4_sim import D4Sim
from intentlog.coordinator import run_once
from intentlog.log import EventLog


class Tick:
    def __init__(self):
        self.value = 0

    def __call__(self):
        self.value += 1
        return float(self.value)


class D4Tests(unittest.TestCase):
    def test_same_inputs_reproduce_full_event_sequence(self):
        async def one():
            log = EventLog(":memory:", clock=Tick())
            domain = D4Sim(m=3, p=0.6, q=0.25, seed=71)
            events = await run_once(log, domain, run_id="same", n=6, k=2, variant="C1")
            log.close()
            return events

        self.assertEqual(asyncio.run(one()), asyncio.run(one()))

    def test_material_and_domain_contract(self):
        domain = D4Sim(m=2, p=1, q=0, seed=3)
        material = domain.load_material()
        self.assertEqual(len(material.units), 2)
        self.assertEqual(len(material.hash), 64)
        self.assertEqual(domain.intent_key({"topic_id": 1}), 1)


if __name__ == "__main__":
    unittest.main()
