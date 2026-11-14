"""AC-01 through AC-03: event ordering, shape, and projection."""

import os
import sqlite3
import tempfile
import unittest

from intentlog.log import EventLog, project_intents


class Tick:
    def __init__(self):
        self.value = 0

    def __call__(self):
        self.value += 1
        return float(self.value)


class EventLogTests(unittest.TestCase):
    def test_contiguous_per_run_sequence_and_event_shape(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "events.sqlite")
            log = EventLog(path, clock=Tick())
            first = log.append("r1", "run_started", {"n": 2})
            second = log.append("r1", "worker_started", {"worker_id": "0"})
            other = log.append("r2", "run_started", {"n": 1})
            third = log.append("r1", "committed", {"intent": {"topic": 1}})
            self.assertEqual([first["seq"], second["seq"], third["seq"]], [1, 2, 3])
            self.assertEqual(other["seq"], 1)
            self.assertEqual([event["seq"] for event in log.read("r1")], [1, 2, 3])
            self.assertEqual(log.latest_seq("r1"), 3)
            self.assertEqual(log.latest_seq("missing"), 0)
            self.assertEqual(
                set(first),
                {"run_id", "seq", "type", "ts", "schema_version", "payload"},
            )
            self.assertEqual(first["schema_version"], 1)
            log.close()

            with sqlite3.connect(path) as conn:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    )
                }
            self.assertEqual(tables, {"events"})

    def test_projection_only_contains_prior_commits(self):
        events = [
            {"seq": 1, "type": "run_started", "payload": {}},
            {"seq": 2, "type": "committed", "payload": {"intent": {"topic": "A"}, "item": "secret"}},
            {"seq": 3, "type": "worker_started", "payload": {}},
            {"seq": 4, "type": "committed", "payload": {"intent": {"topic": "B"}, "item": "secret"}},
        ]
        self.assertEqual(project_intents(events, upto_seq=3), [{"topic": "A"}])
        self.assertEqual(project_intents(events), [{"topic": "A"}, {"topic": "B"}])


if __name__ == "__main__":
    unittest.main()
