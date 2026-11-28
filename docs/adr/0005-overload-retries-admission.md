# ADR 0005: Overload retries and process-local admission control

Status: Accepted (amended after Experiment 004 remediation)

## Context

Experiments 002–003 established financially consistent transfers with idempotency.
Clients that time out cannot know whether the server committed. Retries with the
same idempotency key are safe for duplicates, but under overload retries can
amplify queueing, pool pressure, and tail latency.

Experiment 004 measures that interaction over real HTTP.

The preliminary pilot incorrectly treated a post-`Session()` sleep as
`holding_connection`. SQLAlchemy does not check out a DBAPI connection until
first use, so those runs stressed the server threadpool rather than the pool.
Remediation renamed the legacy behavior to `session_created_before_checkout`
and made `holding_connection` call `session.connection()` before sleeping.

## Decision

1. **Open-loop HTTP load generation.** Offered arrivals are scheduled
   independently of completions. Schedule lag, attempt-limit waits, and
   pending drops are recorded. HTTP client connection limits are explicit.

2. **Idempotent retries.** Every retry of a logical transfer reuses the original
   `Idempotency-Key`. Permanent client/business errors are not retried.

3. **Logical deadlines.** Deadline-aware policies bound attempts plus backoff so
   retries cannot extend forever.

4. **Process-local admission control.** When laboratory mode is enabled, transfer
   requests may be limited with a process-local semaphore (`bounded` or
   `bounded_wait`). Rejected work returns 503 or 429 with `Retry-After`. This is
   **not** a distributed rate limiter across Uvicorn workers or replicas.

5. **Admission before DB checkout.** Transfer dependencies acquire an admission
   permit before opening a SQLAlchemy session when lab admission is enabled.

6. **Laboratory latency injection.** Modes:
   - `before_db` — sleep before Session
   - `session_created_before_checkout` — legacy sleep without checkout
   - `holding_connection` — eager checkout then sleep (true pool hold)

7. **Configurable pools.** `pool_size`, `max_overflow`, `pool_timeout`, and
   `pool_recycle` are settings-driven for experiment comparisons.

8. **Cold-start cells.** Corrected benchmarks start a fresh API process per cell,
   truncate the guarded laboratory database, attribute commits by measured key
   prefix, and require explicit quiescence before claiming recovery.

9. **Corrected retry counters.** `retry_budget_exhausted` counts only operations
   that actually consumed a retry budget; first-attempt failures under `none`
   are `terminal_failure_without_retry`.

## Consequences

- Retries remain financially safe under Experiment 003 guarantees.
- Overload protection is measurable per process, not cluster-wide.
- Throughput comparisons must separate completed logical operations from HTTP
  attempt counts and must not ignore rejection trade-offs.
- Capacity claims must use the true hold mode; preliminary pilot overload
  numbers are not comparable to corrected `holding_connection` results.
- Client timeout is never treated as a confirmed database rollback.
