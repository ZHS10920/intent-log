"""008 AC-05/06. Active owner on one coordinator loop, L log or M inbox."""

import asyncio
import json
from dataclasses import asdict, dataclass
from types import MappingProxyType
from typing import Mapping, Optional, Tuple

from intentlog.local_repair import digest


@dataclass(frozen=True)
class Dependency:
    seq: int
    snapshot: str
    fingerprint: str


@dataclass(frozen=True)
class TestResult:
    suite: str
    dependency: Dependency
    bundle_hash: str
    failed_checks: Tuple[str, ...]


@dataclass(frozen=True)
class StepContext:
    based_on_seq: int
    base_bundle_seq: int
    files: Mapping[str, str]
    dependency: Dependency
    changes: Tuple[Dependency, ...]
    test_result: Optional[TestResult]

    def context_hash(self):
        return digest({
            "based_on_seq": self.based_on_seq, "base_bundle_seq": self.base_bundle_seq,
            "files": dict(self.files), "dependency": asdict(self.dependency),
            "changes": [asdict(change) for change in self.changes],
            "test_result": asdict(self.test_result) if self.test_result else None,
        })


class CheckpointHost:
    """Owns one active work episode. Draft values and snapshots are immutable refs.

    Tool and model callbacks receive isolated step inputs. Keep the context of
    a submit decision to retain its original basis until publication.
    """

    def __init__(self, publisher, draft, *, base_bundle_seq, after_seq=0):
        self.publisher = publisher
        self.draft = dict(draft)
        self.base_bundle_seq = base_bundle_seq
        self._step_lock = asyncio.Lock()
        self._cursor = after_seq
        self._basis = base_bundle_seq
        self._dependency = None
        self._pending = []
        self._for_next_request = ()
        self._test_result = None

    def _record(self, kind, payload):
        p = self.publisher
        return p.log.append(p.run_id, kind, dict(payload, owner=p.owner))

    def _scan(self):
        p = self.publisher
        if p.dependency_inbox is None:
            rows = p.log.connection.execute(
                "SELECT seq, type, payload FROM events WHERE run_id = ? AND seq > ? ORDER BY seq",
                (p.run_id, self._cursor),
            )
            events = [{"seq": seq, "type": kind, "payload": json.loads(payload)}
                      for seq, kind, payload in rows]
        else:
            events = [e for e in p.dependency_inbox if e["seq"] > self._cursor]
        if not any(not e["type"].startswith("checkpoint_") for e in events):
            return
        through = events[-1]["seq"]
        latest = self._pending[-1] if self._pending else self._dependency
        matches = []
        for event in events:
            payload = event["payload"]
            if event["type"] == "bundle_dependency" and payload["owner"] == p.owner:
                if latest is None or payload["fingerprint"] != latest.fingerprint:
                    latest = Dependency(event["seq"], payload["snapshot"], payload["fingerprint"])
                    matches.append(latest)
        self._record("checkpoint_scanned", {
            "from_seq": self._cursor, "scanned_through_seq": through,
            "matched_change_seqs": [change.seq for change in matches],
        })
        self._pending.extend(matches)
        self._cursor = through
        if p.dependency_inbox is not None:
            p.dependency_inbox.clear()

    def _assemble(self):
        dependency = self._pending[-1] if self._pending else self._dependency
        if dependency is None:
            raise ValueError("missing initial dependency")
        # Audit-only progress must not relabel a previously prepared input.
        basis = max(self._basis, self._cursor) if self._pending else self._basis
        return StepContext(basis, self.base_bundle_seq,
                           MappingProxyType(dict(self.draft)), dependency,
                           self._for_next_request + tuple(self._pending), self._test_result)

    def _checkpoint(self):
        self._scan()
        context = self._assemble()
        if self._pending:
            self._record("checkpoint_delivered", {
                "delivered_through_seq": self._cursor, "context_hash": context.context_hash(),
                "matched_change_seqs": [change.seq for change in self._pending],
            })
            self._dependency = context.dependency
            self._basis = context.based_on_seq
            self._for_next_request = context.changes
            self._pending.clear()
        return context

    async def run_test(self, suite, check):
        async with self._step_lock:
            context = self._checkpoint()
            failed = await check(context)
            if not isinstance(failed, (tuple, list)) or not all(isinstance(i, str) for i in failed):
                raise ValueError("expected failed check IDs")
            result = TestResult(suite, context.dependency, digest(dict(context.files)), tuple(failed))
            self._test_result = result
            self._record("checkpoint_test_finished", {
                "suite": suite, "dependency_seq": result.dependency.seq,
                "based_on_seq": context.based_on_seq, "bundle_hash": result.bundle_hash,
                "failed_checks": result.failed_checks,
            })
            self._checkpoint()
            return result

    async def model_step(self, request):
        async with self._step_lock:
            context = self._checkpoint()
            self._for_next_request = ()
            return await request(context)

    async def submit(self, command_id, context):
        return await self.publisher.submit(command_id, context.base_bundle_seq, context.based_on_seq,
                                           context.dependency.seq, context.files)
