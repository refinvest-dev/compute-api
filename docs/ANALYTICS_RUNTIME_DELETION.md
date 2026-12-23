# Analytics runtime deletion

Implements `PUT /trading-review/analytics-runs/{coreAnalysisRunId}/deletion` (`deleteTradingAnalyticsRuntime`),
the ADR-105 C2 / option O1 capability. The contract is
[Context 72b53f2](https://github.com/refinvest-dev/context/commit/72b53f2067de8b11fe9152a4e5c9890852412dc2),
merged to Context `main` in PR #120 and carried by the OpenAPI snapshot since Context `a07559af7b7e`
(`docs/TRADING_RUNTIME_DELETION.md` Analytics section, `TradingAnalyticsRuntimeDeletion*` schemas). The error codes
`DELETION_IDENTITY_CONFLICT` and `RUN_DELETED` (both `409`) are not named in that contract. Go calling this operation and
activating Analysis admission are follow-up work.

The shape and the evidence rules deliberately mirror the Normalization operation
([runtime deletion](TRADING_REVIEW_JOB_RUNTIME.md#fenced-runtime-deletion)); only the identity differs.

## Request and receipt

`ledgerRevisionId`, `deletionRequestId` and `deletionGeneration` (≥ 1) identify the request. The Analytics job's own
`deletionGeneration` is the Run's execution fence (ADR-105 C1) and is stored and echoed, never compared, so the
request carries no input generation. The response echoes the request with `coreAnalysisRunId`, `state`,
`verifiedAbsentAt` and `retryAfterSeconds` (`5` while `PENDING`).

A different `ledgerRevisionId` for the same Run (against the tombstone or an existing job) or a different
`deletionGeneration` for an already saved `deletionRequestId` is `409 DELETION_IDENTITY_CONFLICT` and writes nothing.
Any other failure is `503 TEMPORARY_DEPENDENCY_FAILURE`, `retryable=true`, with no internal detail.

## Tombstone and create serialization

Migration `0019` adds `trading_analytics_deletions` (Run tombstone), `trading_analytics_deletion_receipts` and
`trading_analytics_executions`. It is additive; no existing row is rewritten.

Create and deletion take the same transaction advisory lock, `analytics-run:<coreAnalysisRunId>`, before any other lock
(idempotency key, capacity). Under that lock:

- Deletion first: the tombstone commits, so every later create and replay of that Run, with any `Idempotency-Key`,
  fails `409 RUN_DELETED` and creates no job, grant or attempt. This is also what makes the "create was sent but the
  response was lost" (UNKNOWN) case safe: Go never needs the job ID, and an in-flight create that arrives later is
  fenced.
- Create first: deletion finds the committed job by Run ID and targets it. A job that exists is never mistaken for an
  absent one.

The tombstone keeps `ledgerRevisionId` only. Confirmed receipts are removed 180 days after verification by
`refinvest-cleanup-trading-analytics-jobs`; an unresolved tombstone never expires.

## Stopping the job

Deletion sets `cancellation_requested` on the Run's job and clears its grants and retry flag, but does not rewrite the
status. The flag is part of every worker predicate, so:

- `claim_next` no longer claims it, including an expired `RUNNING` lease;
- `heartbeat`, `fail_attempt` and `publish_completed` match no row, so the running worker learns of the loss at its next
  heartbeat and a late result is discarded without storing a payload (`publish_completed` re-checks the predicate under
  the job row lock immediately before inserting);
- `update_grants` on a Run with a deletion tombstone is rejected `409 RUN_DELETED`, so no input access is recreated. The tombstone,
  not `cancellation_requested`, decides this: the existing cancellation operation sets that flag too, and a cancelled-only job keeps
  its earlier answer, `409 STALE_GRANT_UPDATE` (the job is no longer `PENDING`). The tombstone is read after the job row lock, which
  deletion also holds until it commits, so an update and a deletion are ordered without taking the Run lock (that would invert
  create's Run → idempotency-key order);
- an acknowledgement after the rows are gone finds no job (`404`) and recreates nothing.

## Worker termination evidence

Context left open how Compute confirms that the worker stopped. Analytics differs from Normalization: the worker
calculates in its own process (a lease-renewing thread only), with no child process. A claim therefore writes one row
to `trading_analytics_executions` **inside the claim transaction**: `(job_id, lease_generation)`, the lease owner, host
name, PID and the process birth identity (`process_identity`, Windows creation time or Linux `/proc` start time, so PID
reuse never matches). A claim cannot exist without its guard.

The guard is closed in one of two ways, and only these:

1. **Explicit release.** The worker host calls `release_execution` after the attempt has returned, so the attempt frame
   and with it the downloaded inputs, metrics and result bytes have been discarded. A failed release is retried before
   the next claim. An exception propagating out is not released; the process is going away.
2. **Observed process exit on the same host.** Deletion (and cleanup) compares the recorded host, PID and birth identity
   with the live process; a different birth identity or a missing process proves exit.

Not accepted as evidence: lease expiry, `CANCELLED`/cancellation acknowledgement, `cancellation_requested`, terminal
status, TTL or cleanup timing, a missing job (`404`). A guard of another host, one with missing host, PID or identity,
or one whose process cannot be inspected stays `PENDING`. Every unreleased guard of the Run counts, so a stalled worker
whose lease was reclaimed still blocks `ABSENT`.

Why this evidence: it is the same two-part rule Normalization uses (durable process-identity binding at claim, observer
that trusts only the local OS, explicit release for memory the live parent may still hold), reduced to the Analytics
shape. Alternatives rejected: a heartbeat/lease timeout (a stalled but live worker keeps computing: Analytics has no
enforceable attempt deadline), and killing the worker (it is a long-lived multi-job process, unlike a Normalization
child).

Residual limit: a calculation cannot be interrupted, so deletion stays `PENDING` until it returns. `retryAfterSeconds`
bounds how soon Go asks again; it does not bound the calculation.

## Absence

`ABSENT` is returned only when no live guard remains. Deletion then removes the job, whose dependent rows (attempts,
idempotency, grant updates, cancellations, terminal payloads, acknowledgements, executions) cascade, and re-queries the
job and each dependent table before saving `verified_absent_at`; any leftover raises (`503`) instead of confirming.
Repeated PUTs are idempotent: they keep the first `verifiedAbsentAt`.

`cleanup` (24 hours after terminal) no longer deletes a terminal job whose guard is still unreleased; it first releases
guards whose process is gone on this host, so a crashed worker does not pin the metadata forever.

## Rollout precondition and legacy claims

No backfill is done. A `RUNNING` job claimed by a worker that predates migration `0019` has no guard; deletion treats it
as unverified and stays `PENDING` rather than inventing evidence. A job cancelled through the existing cancellation
operation while an old-code worker was still calculating cannot be detected afterwards. Deploy the migration and the new
worker together, and drain old workers before Go starts calling this operation. Analytics Run admission is not active in
production yet, so no such job is expected.

## Verification

- `tests/test_analytics_deletion.py`: transport, 400/401/409/422/503, identity echo, worker release and release retry,
  and the snapshot fit test.
- `tests/integration/test_postgres_analytics_deletion.py` (PostgreSQL, dedicated `refinvest_integration` database):
  unknown create, create↔deletion races, claim↔deletion races, late result, restart evidence, live child process,
  stalled generation, unverifiable and legacy evidence, receipt expiry, cleanup. Apply migrations `0001`–`0019` first.
