"""Bounded, explicitly routed repair of a published upstream snapshot (009)."""
from dataclasses import dataclass
from types import MappingProxyType
from typing import Awaitable, Callable, FrozenSet, Mapping
import re


@dataclass(frozen=True)
class Transfer:
    source_seq: int
    snapshot: str
    recheck_seq: int
    bundle_seq: int
    downstream: str
    failed_checks: tuple


@dataclass(frozen=True)
class Candidate:
    owner: str
    base_seq: int
    files: Mapping[str, str]


class HandoffRejected(Exception):
    pass


def current_source(log, run_id):
    return next((e['seq'] for e in reversed(log.read(run_id))
                 if e['type']=='upstream_published'), None)


@dataclass(frozen=True)
class UpstreamHandoff:
    owner: str
    paths: FrozenSet[str]
    routes: Mapping[tuple, str]
    # The host binds this callback to the registered upstream owner. Downstream
    # sessions receive neither this capability nor a handle to the publisher.
    edit: Callable[[Transfer], Awaitable[Candidate]]
    build: Callable[[str, Mapping[str,str]], Awaitable[str]]

    timeout_s: float = 60.0

    async def publish(self, log, run_id, job, candidate, command_id, frontier_current):
        files = dict(candidate.files)
        if candidate.owner != self.owner or files.keys() != self.paths or not files:
            raise HandoffRejected('unauthorized_candidate')
        if not all(isinstance(ref,str) and re.fullmatch('[0-9a-f]{64}',ref) for ref in files.values()):
            raise HandoffRejected('invalid_file_ref')
        request = dict(owner=self.owner, base_seq=candidate.base_seq, files=files,
                       recheck_seq=job.recheck_seq, command_id=command_id)
        if candidate.base_seq != job.source_seq:
            raise HandoffRejected('stale_candidate')

        def receipt():
            for event in reversed(log.read(run_id)):
                if event['type']=='upstream_published' and event['payload'].get('command_id')==command_id:
                    if any(event['payload'].get(k)!=v for k,v in request.items()):
                        raise HandoffRejected('command_conflict')
                    return event

        def check_base():
            if current_source(log,run_id)!=job.source_seq or not frontier_current():
                raise HandoffRejected('superseded_handoff')
        previous = receipt()
        if previous:
            return previous
        check_base()
        snapshot = await self.build(job.snapshot, MappingProxyType(files))
        if not isinstance(snapshot,str) or not snapshot or snapshot==job.snapshot:
            raise HandoffRejected('invalid_new_snapshot')
        previous = receipt()
        if previous:
            return previous
        check_base()
        return log.append(run_id,'upstream_published',dict(request,snapshot=snapshot))
