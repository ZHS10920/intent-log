# Order API migration example

[简体中文](README.md)

A owns the contract in `api_contract.json`. B delivers a client (`client.py`) and sample requests (`examples.json`) against v1. C delivers a response formatter (`formatting.py`). A then replaces `status=paid` and `status=pending` with `state=settled` and `state=open`. The response schema stays the same. Run the example and use the events to check why only B needed a repair.

## Run the example

Start with a source tree containing `examples/api_migration.py`. You need macOS with a working `/usr/bin/sandbox-exec`, Python 3 and the `sqlite3` command-line tool. The example runs directly from source with the system Python 3.9.6 and the standard library. It requires no package installation, credentials or model.

From the repository root, run the following command. The example supplies all callbacks and creates a fresh database.

```sh
python3 -B -m examples.api_migration
```

On success the command exits with code 0 and prints one line of JSON. Expect `status` to be `complete` and `repairs` to be `["B"]`. The `final_bundle_seqs` field lists the releases used at completion. If the sandbox self-check fails, the command reports an error and exits with a nonzero code. Retry in a macOS environment that allows the sandbox self-check.

Copy the absolute path from this run’s `evidence` field and use `cd` to enter that directory. Each run gets its own directory. It contains the isolation results in `sandbox.json`, file contents in `objects/` and individual business checks in `final-checks.json`. Read events for all owners with this read-only query.

```sh
sqlite3 -readonly events.sqlite 'SELECT seq, type, payload FROM events ORDER BY seq;'
```

## Verify that only B was repaired

Each row gives an event number (`seq`), a type and a JSON `payload`. The numbers below illustrate one run. Follow the references to the matching `seq` values in your own output. A bundle is the set of files an owner publishes together.

| Question | What to look for in your run | Example result |
|---|---|---|
| What shipped first? | Find the first `bundle_published` for each `owner`, B and C. Record the sequence numbers and `files`. Find A’s subsequent `upstream_published`. | B #4 and C #8, then v2 #10. |
| Which version failed? | B’s `published_bundle_rechecked.bundle_seq` points to the old B release. Follow `dependency_seq` to B’s `bundle_dependency`, then its `source_seq` to v2. Read `failed_checks`. | #13 rechecked #4. Dependency #11 points to #10. The four failures are listed below. |
| Who received a repair job? | Count every `repair_started` in the database. There should be exactly one, with `owner` B and `recheck_seq` pointing to the failed recheck. C’s `bundle_dependency` only records a dependency. | #14 points to #13. C has dependency #12 and zero jobs. |
| Who published a revision? | B’s second `bundle_published` points back to the old B release through `base_bundle_seq`. Its `files` contain both revisions. C has exactly one publication in the entire run. | B #19 builds on #4. C stays at #8. |
| Which versions passed? | On `integration_checked`, verify that `source_seq` points to v2, `failed_checks` is `[]` and `bundle_seqs` selects revised B and original C. Check that `run_finished.evaluation_seq` points to this evaluation, the bundle map matches and `status` is `complete`. | #20 checks B #19 and C #8 against #10. #21 cites #20 at completion. |

The old B release fails `client.paid`, `client.pending`, `examples.paid` and `examples.pending` on v2. Even if the summary lists only B, a missing reference, a second C publication or a failed final check leaves the successful B-only repair unverified.

## Connect your own business logic

Supply file ownership, writable paths, initial contents, check IDs and a way to store and retrieve files. The example uses `ArtifactStore` to save files by content hash. A file reference retrieves the content. A `snapshot` refers to the contract file. The coordinator assigns event sequence numbers.

| Callback signature | Caller and timing | Inputs and return value |
|---|---|---|
| `async validate(refs, snapshot, suite_hash)` | Each `BundlePublisher` calls this during publication checks and post-delivery rechecks. | `refs` maps paths to file references. The `suite_hash` identifies the check suite. Run checks against the given contract and return failed check IDs, or `[]` on success. |
| `async publish_contract()` | After initial delivery, `finish_after_delivery` calls this as `next_publication`. | Takes no arguments. Validate and store v2, then return its snapshot reference. |
| `fingerprint(owner, snapshot)` | The adapter calls this synchronously at registration and the coordinator calls it synchronously after an upstream publication. | Return a fingerprint of the inputs this owner depends on. Query changes affect B. C depends only on the response schema. |
| `async repair(job, context)` | After dispatch, `CheckpointHost.model_step` invokes the deterministic repair callback through the coordinator’s repair step. | Copy `context.files`, read `context.dependency.snapshot` and replace only files in `job.allowed_paths` affected by `job.failed_checks`. Return the complete path-to-reference map. |
| `async evaluate(snapshot, bundles)` | The coordinator calls this for the final check on a fixed snapshot. | Read the contract and each owner’s files from `bundles`. Check the client, sample requests and formatter. Save results in `final-checks.json` and return failed check IDs, or `[]` on success. |

For example, when B’s `validate` returns the four failures above, `repair` returns a single candidate shaped like `{"client.py": "<new client hash>", "examples.json": "<new examples hash>"}`. The two files travel together.

1. Create a `BundlePublisher` for each of B and C. Pass the same log and run ID, plus the owner, paths, suite hash and `validate` for each publisher. Register v1 with `dependency_published(old, fingerprint(owner, old))` and call the returned sequence number `dep`. Submit each initial bundle with `await publisher.submit("initial", 0, dep, dep, files)`. Check that both receipts are `bundle_published`. Store the publishers by owner in `publishers`.
2. Call `await finish_after_delivery(publishers, publish_contract, fingerprint, repair, evaluate, remaining_repairs=dict.fromkeys(publishers, 1))` once. This grants one repair per owner. The coordinator selects rechecks, dispatches repairs and charges the allowance. The `checkpoint_scanned` and `checkpoint_delivered` events trace context delivery. Through `BundlePublisher.submit`, `CheckpointHost.submit` checks base and dependency versions. Look for `bundle_submitted`, `bundle_checked` and, on success, `bundle_published`. The coordinator decides completion from the final evaluation.

See the [example entry point](api_migration.py) and [order checks](../domains/d2_api/__init__.py) for the implementation.
