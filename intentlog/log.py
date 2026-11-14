"""SQLite append-only event log and committed-intent projection (AC-01–03)."""

import json
import sqlite3
import time


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class EventLog:
    def __init__(self, path, clock=None):
        self.connection = sqlite3.connect(path)
        self.clock = clock or time.time
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS events ("
            "run_id TEXT NOT NULL, seq INTEGER NOT NULL, type TEXT NOT NULL, "
            "ts REAL NOT NULL, schema_version INTEGER NOT NULL, payload TEXT NOT NULL, "
            "PRIMARY KEY (run_id, seq))"
        )
        self.connection.commit()

    def append(self, run_id, event_type, payload):
        conn = self.connection
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            event = {
                "run_id": run_id,
                "seq": row[0],
                "type": event_type,
                "ts": float(self.clock()),
                "schema_version": 1,
                "payload": payload,
            }
            conn.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, event["seq"], event_type, event["ts"], 1, canonical_json(payload)),
            )
            conn.commit()
            return event
        except BaseException:
            conn.rollback()
            raise

    def latest_seq(self, run_id):
        return self.connection.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM events WHERE run_id = ?", (run_id,)
        ).fetchone()[0]

    def read(self, run_id):
        rows = self.connection.execute(
            "SELECT run_id, seq, type, ts, schema_version, payload "
            "FROM events WHERE run_id = ? ORDER BY seq", (run_id,)
        )
        return [
            {"run_id": row[0], "seq": row[1], "type": row[2], "ts": row[3],
             "schema_version": row[4], "payload": json.loads(row[5])}
            for row in rows
        ]

    def close(self):
        self.connection.close()


def project_intents(events, upto_seq=None):
    """Rebuild the visible intent list without a separate state table."""
    return [
        event["payload"]["intent"]
        for event in events
        if event["type"] == "committed"
        and (upto_seq is None or event["seq"] <= upto_seq)
    ]
