# ADR 0006: External provider uncertainty and reconciliation

Status: Accepted (amended after Experiment 005 remediation)

## Context

Experiments 001–004 established local financial correctness, idempotency, and
overload behavior inside a single PostgreSQL-backed Transaction API. Experiment
005 asks what happens when that API is locally idempotent but must call an
external payment provider that is not under the same transaction boundary.

An HTTP timeout after a provider commit is not a local rollback. Local
idempotency keys cannot prevent a second external charge unless the provider
itself enforces an idempotency contract. Status lookups that return `NOT_FOUND`
are not proof of non-execution when visibility is delayed or processing is
asynchronous.

## Decision

1. **Independent provider simulator.** Charges live in a separate PostgreSQL
   database (`experiments_provider`) owned by a separate FastAPI process. The
   Transaction API never queries provider tables during business operations.

2. **Durable payment state machine.** Local `PaymentOperation` records move
   through `CREATED → SUBMITTING → SUCCEEDED|FAILED|UNKNOWN`, with
   `RECONCILING` and `MANUAL_REVIEW` for recovery. Confirmed `SUCCEEDED` is
   terminal for automated transitions back to unknown/failed.

3. **No local transaction across HTTP.** Intent and claim commits complete
   before the provider call. Observed outcomes commit after the HTTP call.
   Crashes between these steps are first-class laboratory scenarios.

4. **Stable merchant references.** One logical payment keeps one external
   reference across attempts. Stability enables correlation; it is not provider
   idempotency.

5. **UNKNOWN is first-class.** Ambiguous timeouts persist as `UNKNOWN` and
   remain recoverable after process restart. Client retries of an `UNKNOWN`
   payment do not automatically resubmit to the provider.

6. **Selectable recovery strategies.** Laboratory strategies are independently
   selectable: `blind_retry` (unsafe), `lookup_then_retry`, `conservative`, and
   optional `provider_idempotent`. Blind retry is never the default.

7. **Conservative treatment of NOT_FOUND.** During delayed visibility,
   `NOT_FOUND` keeps the payment unknown and schedules another lookup. It does
   not authorize another charge.

8. **Reconciliation runner.** Database-backed eligibility (`next_reconciliation_at`)
   plus explicit on-demand/lab pass. Multiple observed charges for one reference
   escalate to `MANUAL_REVIEW`. Exhausted lookup budgets escalate rather than
   guessing.

9. **Fictional money only.** No real payment processors, credentials, or
   customers. Fault injection requires laboratory flags.

## Amendment (remediation)

1. **Lease ≠ provider outcome.** Expired `SUBMITTING` ownership abandons to
   `UNKNOWN` and reconciliation. A durable `payment_submission_attempts` row
   marked `DISPATCHED` before HTTP records that an external call may be in
   flight. Lease reclaim must not issue another non-idempotent charge.
2. **Post-success discrepancy audit.** `SUCCEEDED` remains terminal for the
   payment outcome. An independent ordinary-status audit can open
   `external_discrepancy_status=open` when multiple provider charges appear
   later. No automatic refund.
3. **Accounting boundary.** `PaymentOperation` is not Experiment 002 ledger
   settlement. Local outcomes and external charges are measured separately.
4. **Metrics.** Outbound provider calls are instrumented by kind and purpose
   (schema v2); laboratory `include_hidden` lookups are tagged separately.

## Consequences

- Local payment uniqueness does not prove exactly-once external effects.
- Duplicate provider charges are detectable in audit even when local payment
  status is `SUCCEEDED` (via discrepancy status, not by rewriting success).
- Exactly-once external execution cannot be promised when the provider offers
  neither idempotency nor authoritative absence semantics.
- Recovery trades resolution latency and operator escalation for safety.

## Rejected alternatives

- Two-phase commit / distributed transactions across API and provider.
- Holding a local SQL transaction open during the provider HTTP call.
- Treating HTTP 500/timeout as confirmed non-execution.
- Message brokers or workflow engines (reserved for later experiments).
- Making blind retry the production-like default.
