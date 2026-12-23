"""008 AC-12: coordinator-side publication for a single run and bundle owner.

The adapter owns immutable content-addressed files and dependency snapshots.
Call all methods on the coordinator's single asyncio loop. Only validation
may yield. The event log is the source of current versions and receipts.
"""

import asyncio
from collections import deque
from types import MappingProxyType

from intentlog.local_repair import digest


class BundlePublisher:
    def __init__(self, log, run_id, owner, paths, suite_hash, validate, *, direct_messages=False):
        self.log = log
        self.run_id = run_id
        self.owner = owner
        self.paths = frozenset(paths)
        if not self.paths:
            raise ValueError("empty bundle manifest")
        self.suite_hash = suite_hash
        self.validate = validate
        self.dependency_inbox = deque() if direct_messages else None
        # M keeps receipts after a checkpoint consumes the inbox. L projects them from the log.
        self._message_receipts = {} if direct_messages else None
        self._pending_checks = set()

    def _events(self):
        return [event for event in self.log.read(self.run_id)
                if event["type"].startswith("bundle_") and event["payload"]["owner"] == self.owner]

    def _append(self, kind, payload):
        return self.log.append(self.run_id, kind, dict(payload, owner=self.owner))

    def dependency_published(self, snapshot_ref, fingerprint, *, source_seq=None):
        """Register an owner projection. Redelivery of a named source returns its original seq."""
        if not all(isinstance(value, str) and value for value in (snapshot_ref, fingerprint)):
            raise ValueError("expected immutable snapshot and fingerprint references")
        payload = {"snapshot": snapshot_ref, "fingerprint": fingerprint}
        if source_seq is not None:
            if type(source_seq) is not int or source_seq <= 0:
                raise ValueError("expected a positive upstream publication seq")
            payload["source_seq"] = source_seq
            if self._message_receipts is None:
                previous = next((e for e in self._events() if e["type"] == "bundle_dependency"
                                 and e["payload"].get("source_seq") == source_seq), None)
            else:
                previous = self._message_receipts.get(source_seq)
            if previous is not None:
                if previous["payload"] != dict(payload, owner=self.owner):
                    raise ValueError("conflicting projection for upstream publication")
                return previous["seq"]
        event = self._append("bundle_dependency", payload)
        if self.dependency_inbox is not None:
            if source_seq is not None:
                self._message_receipts[source_seq] = event
            self.dependency_inbox.append(event)
        return event["seq"]

    @staticmethod
    def _published(events):
        return next((event for event in reversed(events)
                     if event["type"] == "bundle_published"), None)

    def current(self):
        return self._published(self._events())

    def dependency_version(self, seq=None):
        """Project a specific dependency publication or the latest for this owner."""
        return next(e for e in reversed(self._events()) if e["type"] == "bundle_dependency"
                    and (seq is None or e["seq"] == seq))

    @property
    def pending_checks(self):
        """Completion signals for validation callbacks currently in flight."""
        return tuple(self._pending_checks)

    async def check_files(self, files, snapshot):
        done = asyncio.get_running_loop().create_future()
        self._pending_checks.add(done)
        try:
            result = await self.validate(MappingProxyType(dict(files)), snapshot, self.suite_hash)
            if not isinstance(result, (tuple, list)) or not all(isinstance(i, str) and i for i in result):
                raise ValueError("expected failed check IDs")
            return list(result)
        finally:
            self._pending_checks.remove(done)
            done.set_result(None)

    async def submit(self, command_id, base_bundle_seq, based_on_seq, dependency_seq, files,
                     *, max_rechecks=1):
        """Validate frozen path-to-SHA256 references. Return the terminal event.

        validate(files, dependency_snapshot_ref, suite_hash) returns a list
        or tuple of failed check IDs; an empty result denotes success.
        Version zero denotes an owner with no previously published bundle.
        """
        files = dict(files)
        if files.keys() != self.paths or any(
                not isinstance(ref, str) or len(ref) != 64 or
                any(c not in "0123456789abcdef" for c in ref) for ref in files.values()):
            raise ValueError("expected one SHA256 file reference per owned path")
        if not isinstance(command_id, str) or not command_id:
            raise ValueError("expected command ID")
        if type(max_rechecks) is not int or max_rechecks < 0:
            raise ValueError("invalid recheck allowance")

        events = self._events()
        if not (all(type(seq) is int for seq in (base_bundle_seq, based_on_seq, dependency_seq))
                and 0 <= base_bundle_seq <= based_on_seq <= self.log.latest_seq(self.run_id)
                and dependency_seq <= based_on_seq and any(
                    e["type"] == "bundle_dependency" and e["seq"] == dependency_seq
                    for e in events)):
            raise ValueError("invalid submission context")
        request = dict(command_id=command_id, base_bundle_seq=base_bundle_seq,
                       based_on_seq=based_on_seq, dependency_seq=dependency_seq,
                       files=files, bundle_hash=digest(files), suite_hash=self.suite_hash,
                       max_rechecks=max_rechecks)
        previous = [e for e in events if e["payload"].get("command_id") == command_id]
        if previous:
            if previous[0]["payload"] != dict(request, owner=self.owner):
                raise ValueError("command identity mismatch")
            if previous[-1]["type"] in ("bundle_published", "bundle_confirmed", "bundle_rejected"):
                return previous[-1]
            raise ValueError("command already submitted")
        self._append("bundle_submitted", request)
        checked = None
        remaining = max_rechecks
        failed = ()
        while True:
            events = self._events()
            current = self._published(events)
            current_seq = current["seq"] if current else 0
            dependency = next(e for e in reversed(events) if e["type"] == "bundle_dependency")
            receipt = dict(request, current_base_seq=current_seq, current_dependency_seq=dependency["seq"])
            if current_seq != base_bundle_seq:
                return self._append("bundle_rejected", dict(receipt, reason="stale_base"))
            if checked is not None:
                # This result belongs to the previous await. Only the short
                # section starting at the fresh projection may publish it.
                receipt["validated_dependency_seq"] = checked["seq"]
                if checked["payload"]["fingerprint"] == dependency["payload"]["fingerprint"]:
                    if failed:
                        return self._append("bundle_rejected", dict(receipt, reason="failed_checks",
                                                                   failed_checks=failed))
                    if current and current["payload"]["files"] == files:
                        return self._append("bundle_confirmed", receipt)
                    return self._append("bundle_published", receipt)
                if remaining == 0:
                    return self._append("bundle_rejected", dict(receipt, reason="recheck_limit"))
                remaining -= 1

            checked = dependency
            failed = await self.check_files(files, checked["payload"]["snapshot"])
            self._append("bundle_checked", dict(command_id=command_id, bundle_hash=request["bundle_hash"],
                                                suite_hash=self.suite_hash, dependency_seq=checked["seq"],
                                                failed_checks=failed))
