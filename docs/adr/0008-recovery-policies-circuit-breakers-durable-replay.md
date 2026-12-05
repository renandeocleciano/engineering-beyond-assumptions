# ADR 0008 — Recovery Policies, Circuit Breakers, and Durable Replay

**Status:** Accepted (Experiment 007)

**Date:** 2026-12-05

## Context

Experiment 006 made payment publication durable via a transactional outbox and kept
consumer projections unique under at-least-once delivery. Experiment 007 asks whether
recovery mechanisms themselves can amplify an outage, overload a recovering dependency,
and delay completion of otherwise valid business operations.

## Decision

1. **Retries can amplify failures.** Immediate retry of transient downstream faults is a
   laboratory baseline. It increases HTTP attempts without increasing logical completions
   while the dependency is unavailable.
2. **Circuit Breakers do not replace retry budgets.** Breakers stop protected calls; budgets
   bound actual downstream attempts. Both are required. Breaker short-circuits do **not**
   consume the per-operation HTTP retry budget.
3. **OPEN must not lose work.** Breaker rejection schedules durable `retry_work` and ACKs
   only after that schedule commits. Messages are not discarded because the breaker is open.
4. **Local vs coordinated breaker state.** Each worker owns a local CLOSED/OPEN/HALF_OPEN
   machine. Optional PostgreSQL probe leases limit aggregate HALF_OPEN probes.
5. **Half-open probes are bounded.** Local `half_open_max_probes` plus optional coordinated
   leases reduce recovery storms; coordination has its own latency and failure modes.
6. **Retry scheduling ownership uses SKIP LOCKED claims** with lease expiry so crashed
   workers do not permanently strand work.
7. **Durable retry state** lives in the consumer database (`READY|SCHEDULED|CLAIMED|
   COMPLETED|EXHAUSTED|PARKED|UNKNOWN`).
8. **DLQ semantics** inherit Experiment 006: permanent/poison → reject to DLQ; transient →
   durable schedule; exhausted → visible unresolved work.
9. **Controlled replay** requires authorization rows, readiness checks, and ownership.
   Blind replay is an intentionally unsafe baseline.
10. **Ambiguous outcomes** (commit-then-timeout) become `UNKNOWN` and reconcile by stable
    `operation_id` before blind resubmission claims failure.
11. **Downstream business-effect idempotency** is enforced independently of consumer event
    dedupe via stable `operation_id` + request fingerprint.
12. **Bulkheads** separate fresh / retry / replay / probe concurrency.
13. **Aggregate-gap handling** is a narrow supplemental park (`aggregate_gap_blocks`); full
    ordered event-sourcing is deferred to Experiment 008 candidates.
14. **Performance trade-offs** are measured as attempt amplification, useful completion
    ratio, recovery duration, and breaker rejection counts—not as request throughput alone.
15. **Operational failure modes** include coordination DB outage, lease expiry races, and
    classic-queue DLX limitations inherited from Experiment 006.
16. **Unresolved questions** remain: quorum-queue delivery limits, multi-region breaker
    coordination, and authoritative aggregate rebuild.

## Consequences

### Positive

- Amplification and breaker protection are comparable under the same offered workload.
- Unresolved operations remain inspectable after exhaustion or parking.
- Replay preserves original event and operation identity.

### Negative / limitations

- Single-host laboratory topology; not a production HA claim.
- Downstream service is a simulated reporting effect, not settlement.
- Coordinated probe leases are PostgreSQL-backed and add coordination cost.
- Classic RabbitMQ queues inherit Exp006 delivery-limit caveats.

## Alternatives considered

- **Large CB frameworks:** rejected; explicit state machine keeps tests deterministic.
- **In-memory-only coordination:** rejected for distributed-coordination claims.
- **Kafka / Redis / Temporal / Celery / K8s:** explicitly out of scope for Experiment 007.
