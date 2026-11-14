# intent-log

**[English](README.md) · [简体中文](README.zh-CN.md)**

**A coordination component for parallel AI agents: shared decision logs, dependency tracking, and local repair.**

intent-log is being built to connect to agent runtimes. Its purpose is to let agents work in parallel, exchange consequential decisions through a log, and repair affected work when a dependency changes—while unrelated tasks continue.

**Status:** component prototype. The decision log and bounded repair runtime exist. A reusable agent integration interface and a repository-agent reference adapter are being designed in [spec 008](specs/008-repository-agent-local-repair.md); they are not available as a stable SDK yet.

## What it does

Consider three agents working on an API project:

- Agent A changes an API contract.
- Agent B is writing a client against the previous contract.
- Agent C is working on an independent module.

The intended workflow is for A's published decision to enter the shared log, for B to receive the relevant change at a checkpoint, and for the coordinator to validate and schedule local repair where needed. C can continue its own work. The component tracks which versions each result used and checks those versions before accepting a replacement.

## Component responsibilities

| Responsibility | Purpose |
|---|---|
| Decision log | Give published decisions an ordered, inspectable history. |
| Context and dependency tracking | Record what each submission was based on using sequence numbers and dependency versions. |
| Change delivery | Supply relevant updates at agent checkpoints, with a consumption boundary. |
| Validation and local repair | Recheck affected work and give its owner a bounded repair task when checks fail. |
| Publication and completion checks | Prevent old candidates from overwriting newer work or an unfinished repair from being counted as complete. |

The coordinator is the only log writer; agents submit decisions and candidates through their adapter. Logs hold decisions, version references, and results rather than token streams or private reasoning.

## How agents will connect

The planned integration boundary is an adapter around an agent's existing work loop. The agent runtime owns model calls and tool execution; intent-log coordinates shared decisions, dependency changes, and repair work.

```mermaid
flowchart LR
    Agents[Parallel agents] <--> Adapter[Runtime adapter]
    Adapter <--> Coordinator[intent-log coordinator]
    Coordinator --> Log[Decision log]
    Coordinator <--> Checks[Validation callbacks]
    Coordinator --> Repair[Local repair task]
    Repair --> Adapter
```

This diagram describes the target integration model. The reusable adapter contract remains under review in spec 008.

| Integration point | What the runtime supplies or receives |
|---|---|
| Task context | Task identity, owner, allowed changes, artifact snapshot, and declared dependencies. |
| Safe checkpoint | Relevant decisions since the last consumed boundary, delivered before the next model step. |
| Candidate submission | Artifact references, the base version, and the dependency versions actually used. |
| Repair handling | Changed dependencies, failed checks, the permitted repair scope, and the remaining budget. |

Integration requires a validation callback that can check the task's actual invariants. The first adapter will use explicit dependencies and file ownership; automatic discovery of arbitrary semantic dependencies is future work. Initial work completion does not end repair responsibility until the enclosing run has finished.

## Available today

- **Decision-log primitive:** [`EventLog`](intentlog/log.py) provides SQLite append, ordered reads, and sequence tracking.
- **Bounded coordination and repair:** [`reactive_repair.py`](intentlog/reactive_repair.py) implements dependency rechecks, repair scheduling, owner reactivation, and completion checks for the current bounded task shape. Its entry point still uses experiment-specific configuration.
- **Domain integration example:** [`domains/d2_api/`](domains/d2_api/__init__.py) supplies artifact generation, dependency fingerprints, and validation for the API migration task.
- **Next integration milestone:** [008](specs/008-repository-agent-local-repair.md) proposes a component integration prototype, a file-and-test agent reference adapter, and integration documentation. It is a draft awaiting review.

Source code is available in this repository. There is no published package or stable cross-framework adapter API yet.

## Try the log primitive

Clone the repository and run this coordinator-side example from its root:

```bash
git clone https://github.com/ZHS10920/intent-log.git
cd intent-log
```

```python
from intentlog.log import EventLog

log = EventLog(":memory:")
cursor = 0

# Application-defined event, appended by the coordinator.
log.append("demo", "contract_changed", {
    "worker_id": "api-agent",
    "query_parameter": "state",
})
updates = [event for event in log.read("demo") if event["seq"] > cursor]
print([(event["seq"], event["type"]) for event in updates])
cursor = updates[-1]["seq"] if updates else cursor
log.close()
```

Expected output: `[(1, 'contract_changed')]`. This demonstrates storage and cursor-based consumption using the existing API. The application-defined event does not automatically trigger repair; that requires coordinator and adapter integration.

The implementation uses the Python standard library. Current [project metadata](pyproject.toml) declares Python 3.13 or later. This example needs no API key or model calls.

## Documentation

- [Agent integration design — spec 008](specs/008-repository-agent-local-repair.md): proposed lifecycle, tools, permissions, and acceptance criteria.
- [Development and validation](docs/development.md): test commands, fresh-clone limitations, and offline validation.
- [Specs and design history](specs/README.md): component behavior and design decisions. Detailed specs are currently primarily in Chinese.
- [Local repair validation](specs/007-evidence.md) and [earlier findings](reports/phase-a-synthesis.md): evidence behind the mechanisms and their current limits.

Existing validation covers small, explicit-dependency tasks. General repository integration, production operation, and consistent performance benefits remain to be established.
