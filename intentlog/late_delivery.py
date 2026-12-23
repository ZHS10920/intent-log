"""Bounded post-delivery repair, including optional owner handoff (008/009)."""

import asyncio
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import FrozenSet, Tuple

from intentlog.checkpoints import CheckpointHost, Dependency, StepContext
from intentlog.handoff import HandoffRejected, Transfer, current_source


@dataclass(frozen=True)
class RepairJob:
    owner: str
    change_seq: int
    recheck_seq: int
    allowed_paths: FrozenSet[str]
    failed_checks: Tuple[str, ...]
    remaining_repairs: int  # Includes the episode being dispatched.


class _Incomplete(Exception):
    """One owner cannot deliver; collect in-flight siblings before finishing."""

    def __init__(self, reason, **detail):
        super().__init__(reason)
        self.detail = dict(reason=reason, **detail)


async def _run_repair(publisher, release, job, command_id, repair):
    session = CheckpointHost(publisher, release["payload"]["files"], base_bundle_seq=release["seq"],
                             after_seq=release["seq"])

    async def repair_step(context):
        candidate = await repair(job, context)
        return replace(context, files=MappingProxyType(dict(candidate)))

    candidate = await session.model_step(repair_step)
    return await session.submit(command_id, candidate)


async def _wait_for_checks(publishers):
    # A completed validation may start a recheck before its candidate publishes.
    while True:
        pending = [check for publisher in publishers.values() for check in publisher.pending_checks]
        if not pending:
            return
        await asyncio.wait(pending)


async def finish_after_delivery(publishers, next_publication, fingerprint, repair, evaluate,
                                *, remaining_repairs, initial_work=None, handoff=None,
                                delivery_routes=None, verify_rejection=None):
    """Run-level coordinator for the bounded post-delivery phase.

    Owners either have a published initial bundle or supply an initial_work
    callback which completes their work and returns its AC-12 receipt. The upstream
    adapter supplies one validated immutable snapshot ref. The domain projects
    its fingerprint per owner. repair(job, context) runs a fresh episode and
    returns a complete file-ref mapping; evaluate(snapshot, bundles) returns
    failed integration check IDs. With delivery_routes, external executors
    receive frozen inputs, not a model checkpoint. Only listed failures can
    reopen work, including a rejected first delivery proven valid on its basis.
    An optional domain verifier can also authorize a reproducible initial
    failure. Its decision shares the same owner allowance and version checks.
    """
    publishers = dict(publishers)
    if delivery_routes is not None and handoff:
        raise ValueError("choose downstream delivery or upstream handoff")
    initial_work = dict(initial_work or {})
    if initial_work.keys() - publishers.keys():
        raise ValueError("initial work has an undeclared owner")
    first = next(iter(publishers.values()), None)
    if first is None:
        raise ValueError("expected delivered owners")
    log, run_id = first.log, first.run_id
    deliveries = {}
    for owner, publisher in publishers.items():
        if (publisher.owner != owner or publisher.run_id != run_id or publisher.log is not log
                or type(remaining_repairs.get(owner)) is not int or remaining_repairs[owner] < 0):
            raise ValueError("invalid owner, run or repair allowance")
        deliveries[owner] = publisher.current()
        if deliveries[owner] is None and owner not in initial_work:
            raise ValueError("missing initial bundle")
    remaining_repairs = dict(remaining_repairs)

    if handoff and (handoff.owner in publishers or type(remaining_repairs.get(handoff.owner)) is not int
                    or remaining_repairs[handoff.owner] < 0):
        raise ValueError("invalid upstream owner or allowance")

    events = log.read(run_id)
    if any(e["type"] == "late_phase_started" for e in events):
        finished = next((e for e in reversed(events) if e["type"] == "run_finished"), None)
        if finished:
            return finished
        raise ValueError("post-delivery phase already started")

    def bundle_seqs():
        return {owner: release["seq"] for owner, release in deliveries.items() if release is not None}

    def finish(status, **detail):
        if status != "complete":
            # A cancelled callback may have already published before returning
            # its receipt. Account for every committed bundle at shutdown.
            deliveries.update({owner: p.current() for owner, p in publishers.items()})
        return log.append(run_id, "run_finished", dict(status=status, bundle_seqs=bundle_seqs(),
                                                       remaining_repairs=dict(remaining_repairs), **detail))

    log.append(run_id, "late_phase_started", {"initial_bundle_seqs": bundle_seqs(),
                                              "remaining_repairs": dict(remaining_repairs)})
    dependencies = {}

    async def publish_upstream():
        snapshot = await next_publication()
        if not isinstance(snapshot, str) or not snapshot:
            raise ValueError("expected upstream snapshot ref")
        source = log.append(run_id, "upstream_published", {"snapshot": snapshot})
        return project_source(source)

    def project_source(source):
        snapshot = source["payload"]["snapshot"]
        projections = {owner: fingerprint(owner, snapshot) for owner in publishers}
        for owner, publisher in publishers.items():
            dependencies[owner] = publisher.dependency_published(
                snapshot, projections[owner], source_seq=source["seq"])
        return snapshot, source, projections

    def still_current(owner):
        publisher = publishers[owner]
        return (publisher.current()["seq"] == deliveries[owner]["seq"]
                and publisher.dependency_version()["seq"] == dependencies[owner])

    failures = []

    async def recheck(owner, snapshot):
        publisher = publishers[owner]
        release = deliveries[owner]
        failed = await publisher.check_files(release["payload"]["files"], snapshot)
        check = log.append(run_id, "published_bundle_rechecked", {
            "owner": owner, "bundle_seq": release["seq"], "bundle_hash": release["payload"]["bundle_hash"],
            "dependency_seq": dependencies[owner], "suite_hash": publisher.suite_hash,
            "failed_checks": failed,
        })
        if not still_current(owner):
            raise _Incomplete("superseded_recheck", owner=owner)
        return check

    async def recheck_original(owner, receipt, upstream):
        """A rejection is evidence, never a published base."""
        publisher = publishers[owner]
        data = receipt["payload"]
        def latest_command():
            return next((e for e in reversed(log.read(run_id))
                         if e["type"].startswith("bundle_") and e["payload"].get("owner") == owner
                         and "command_id" in e["payload"]), None)

        verifier = verify_rejection if delivery_routes and owner in delivery_routes else None
        if (delivery_routes is None or data["reason"] != "failed_checks"
                or data["base_bundle_seq"] or publisher.current() is not None
                or (not verifier and data["dependency_seq"] == data["validated_dependency_seq"])):
            raise _Incomplete(data["reason"], owner=owner, receipt_seq=receipt["seq"])
        await upstream
        old = publisher.dependency_version(data["dependency_seq"])["payload"]
        current = publisher.dependency_version()
        allowed = {current["seq"]}
        if verifier:
            allowed.add(data["dependency_seq"])
        if (latest_command() != receipt or current["seq"] != dependencies[owner]
                or data["validated_dependency_seq"] not in allowed
                or (not verifier and old["fingerprint"] == current["payload"]["fingerprint"])):
            raise _Incomplete("superseded_rejection", owner=owner)
        failed = await publisher.check_files(data["files"], old["snapshot"])
        check = log.append(run_id, "candidate_basis_checked", {
            "owner": owner, "receipt_seq": receipt["seq"], "bundle_hash": data["bundle_hash"],
            "dependency_seq": data["dependency_seq"], "suite_hash": publisher.suite_hash,
            "failed_checks": failed,
        })
        reason = None
        if verifier:
            reason = await verifier(owner, receipt, failed)
            if not isinstance(reason, str) or not reason:
                raise _Incomplete("unverified_rejection", owner=owner, check_seq=check["seq"])
        elif failed:
            raise _Incomplete("failed_on_original_basis", owner=owner, check_seq=check["seq"])
        if latest_command() != receipt or publisher.dependency_version() != current:
            raise _Incomplete("superseded_rejection", owner=owner)
        await dispatch(owner, receipt, receipt, reason)

    async def settle(owner, upstream):
        publisher = publishers[owner]
        receipt = deliveries[owner]
        if owner in initial_work:
            receipt = await initial_work[owner]()
            if receipt["run_id"] != run_id or receipt["payload"]["owner"] != owner:
                raise ValueError("initial receipt belongs to a different owner or run")
            if receipt["type"] == "bundle_rejected":
                return await recheck_original(owner, receipt, upstream)
            if receipt["type"] not in ("bundle_published", "bundle_confirmed"):
                raise ValueError("expected a terminal publication receipt")
            current = publisher.current()
            seq = (receipt["seq"] if receipt["type"] == "bundle_published"
                   else receipt["payload"]["current_base_seq"])
            if current is None or current["seq"] != seq:
                raise _Incomplete("superseded_initial", owner=owner)
            deliveries[owner] = current

        snapshot, _, projections = await upstream
        release = deliveries[owner]
        checked = publisher.dependency_version(receipt["payload"]["validated_dependency_seq"])
        if checked["payload"]["fingerprint"] == projections[owner]:
            return
        check = await recheck(owner, snapshot)
        failed = check["payload"]["failed_checks"]
        if handoff and failed:
            failures.append(check)
            return
        if not failed:
            return
        await dispatch(owner, release, check)

    async def dispatch(owner, release, check, reason=None):
        publisher = publishers[owner]
        failed = check["payload"]["failed_checks"]
        if delivery_routes is not None and not set(failed) <= set(delivery_routes.get(owner, ())):
            raise _Incomplete("no_authorized_target", owner=owner)
        if remaining_repairs[owner] == 0:
            raise _Incomplete("repair_exhausted", owner=owner)
        job = RepairJob(owner, dependencies[owner], check["seq"], publisher.paths,
                        tuple(failed), remaining_repairs[owner])
        episode = log.append(run_id, "repair_started", {
            "owner": owner, "change_seq": job.change_seq, "recheck_seq": check["seq"],
            "remaining_after_dispatch": job.remaining_repairs - 1,
            **({"reason": reason} if reason else {}),
        })
        remaining_repairs[owner] = episode["payload"]["remaining_after_dispatch"]
        command_id = "late-repair-" + str(episode["seq"])
        if delivery_routes is None:
            receipt = await _run_repair(publisher, release, job, command_id, repair)
        else:
            base = release["seq"] if release["type"] == "bundle_published" else 0
            dep = publisher.dependency_version(job.change_seq)["payload"]
            dependency = Dependency(job.change_seq, dep["snapshot"], dep["fingerprint"])
            context = StepContext(episode["seq"], base, MappingProxyType(release["payload"]["files"]),
                                  dependency, (dependency,), None)
            files = await repair(job, context)
            receipt = await publisher.submit(command_id, base, context.based_on_seq, job.change_seq, files)
        if receipt["type"] == "bundle_rejected":
            raise _Incomplete(receipt["payload"]["reason"], owner=owner, receipt_seq=receipt["seq"])
        if receipt["type"] == "bundle_published":
            deliveries[owner] = receipt

    upstream = asyncio.create_task(publish_upstream())
    tasks = [upstream] + [asyncio.create_task(settle(owner, upstream)) for owner in publishers]
    try:
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        snapshot, source, _ = upstream.result()
        transfer = None
        if handoff and failures:
            if len(failures) != 1:
                raise _Incomplete("multiple_failed_owners")
            check = failures[0]
            data = check["payload"]
            owner = data["owner"]
            failed = tuple(data["failed_checks"])
            if any(handoff.routes.get((owner, item)) != handoff.owner for item in failed):
                raise _Incomplete("no_authorized_target")
            if not remaining_repairs[handoff.owner]:
                raise _Incomplete("repair_exhausted", owner=handoff.owner)
            def frontier_current():
                return all(still_current(o) for o in publishers)
            if not frontier_current() or current_source(log,run_id) != source["seq"]:
                raise _Incomplete("superseded_handoff")
            job = Transfer(source["seq"], snapshot, check["seq"], data["bundle_seq"], owner, failed)
            remaining_repairs[handoff.owner] -= 1
            transfer = log.append(run_id,"repair_transferred",dict(
                source_seq=job.source_seq, bundle_seq=job.bundle_seq, recheck_seq=job.recheck_seq,
                downstream=owner, owner=handoff.owner, failed_checks=list(failed),
                allowed_paths=sorted(handoff.paths), remaining_after_dispatch=remaining_repairs[handoff.owner]))
            try:
                candidate = await asyncio.wait_for(handoff.edit(job), handoff.timeout_s)
                command = "transfer-" + str(transfer["seq"])
                source = await asyncio.wait_for(
                    handoff.publish(log, run_id, job, candidate, command, frontier_current),
                    handoff.timeout_s)
            except asyncio.TimeoutError:
                raise _Incomplete("handoff_timeout")
            except HandoffRejected as exc:
                raise _Incomplete(str(exc))
            except Exception as exc:
                raise _Incomplete("handoff_failed", error=type(exc).__name__)
            snapshot, source, _ = project_source(source)
            corrected = [await recheck(o,snapshot) for o in publishers]
            if any(e["payload"]["failed_checks"] for e in corrected):
                raise _Incomplete("failed_corrected_recheck")
        await _wait_for_checks(publishers)
        while all(publisher.dependency_version()["seq"] == dependencies[owner]
                  for owner, publisher in publishers.items()):
            if handoff and (current_source(log,run_id) != source["seq"] or
                            not all(still_current(o) for o in publishers)):
                return finish("incomplete", reason="superseded_integration")
            deliveries.update({owner: p.current() for owner, p in publishers.items()})
            bundles = MappingProxyType({
                owner: MappingProxyType(release["payload"]["files"]) for owner, release in deliveries.items()
            })
            failed = await evaluate(snapshot, bundles)
            if not isinstance(failed, (list, tuple)) or not all(isinstance(i, str) and i for i in failed):
                raise ValueError("expected failed integration check IDs")
            evaluation = log.append(run_id, "integration_checked", {
                "source_seq": source["seq"], "dependency_seqs": dependencies,
                "bundle_seqs": bundle_seqs(), "failed_checks": list(failed),
            })
            await _wait_for_checks(publishers)
            # No await between checking the publication frontier and committing the terminal event.
            if (handoff or delivery_routes is not None) and current_source(log,run_id) != source["seq"]:
                log.append(run_id, "integration_invalidated", {"evaluation_seq": evaluation["seq"]})
                return finish("incomplete", reason="superseded_integration")
            if all(still_current(owner) for owner in publishers):
                if transfer and not failed:
                    log.append(run_id,"handoff_resolved",{"transfer_seq":transfer["seq"],
                               "source_seq":source["seq"],"evaluation_seq":evaluation["seq"]})
                return finish("incomplete" if failed else "complete", evaluation_seq=evaluation["seq"])
            log.append(run_id, "integration_invalidated", {"evaluation_seq": evaluation["seq"]})
        # This phase owns one upstream publication. A new upstream requires settlement first.
        return finish("incomplete", reason="superseded_integration")
    except _Incomplete as error:
        return finish("incomplete", **error.detail)
    except asyncio.CancelledError:
        finish("interrupted", reason="cancelled")
        raise
    except Exception as exc:
        finish("interrupted", reason=type(exc).__name__)
        raise
