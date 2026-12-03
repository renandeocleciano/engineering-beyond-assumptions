# Experiment 006 — Technical Evidence Report

**Verdict:** READY WITH QUALIFICATIONS  
**Date:** 2026-12-03  
**Baseline SHA (pre-implementation):** `204d745c0057f41488dcf1f56458c032d2aff6fb`  
**Alembic head:** `006`  
**Stack:** Python 3.13.11, FastAPI 0.165.0, SQLAlchemy 2.1.9, PostgreSQL 17, RabbitMQ 4.0.9, aio-pika 9.6.2

## A. Executive Summary

Experiment 006 extends the financial Transaction API with a transactional outbox, an
independent RabbitMQ relay, and an independent consumer projection database. The unsafe
direct-publish path loses events after payment commit. The outbox path keeps event intent
durable across crashes. Relay recovery after confirm-before-mark can republish the same
logical `event_id`. Safe consumers apply one reporting projection under duplicate delivery
and after crash-before-ACK redelivery. Claims are limited to the demonstrated single-host
lab failure model.

## B. Architecture Verification

| Component | Ownership |
| --- | --- |
| Transaction API + `outbox_events` | `experiments` PostgreSQL |
| Provider simulator | `experiments_provider` |
| Consumer projection | `experiments_consumer` |
| Broker | RabbitMQ 4.0-management, classic durable queues |

Topology: `payments.events` topic exchange, `payments.succeeded` queue with DLX/DLQ,
publisher confirms, mandatory publish, manual consumer ACKs.

Transaction boundaries:

1. Payment `SUCCEEDED` + outbox insert commit together (default `payment_publication_mode=outbox`).
2. Relay claim commits before broker I/O; `PUBLISHED` mark is conditional on claim ownership.
3. Consumer processed-event + projection commit before ACK.

## C. Unsafe Dual-Write Reproduction

Scenario A (`direct` mode + crash after payment commit before publish):

- Payment status `SUCCEEDED`
- No outbox row
- Queue depth 0
- No consumer projection

Matrix: A×3 = pass.

## D. Outbox Atomicity

- Commit path inserts one logical outbox event (`uuid5` identity).
- Rollback drops payment and outbox together.
- Repeat success does not create a second logical event.
- Concurrent enqueue is constrained by `uq_outbox_logical_event`.

Scenario B: crash after outbox commit leaves `PENDING` row with `SUCCEEDED` payment. B×3 pass.

## E. Relay Failure

Scenario C: relay worker hard-exits after broker confirm checkpoint
`AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE`. A second relay recovers (lease expiry) and marks
`PUBLISHED`. Duplicate physical publication path is exercised through real recovery, not
synthetic duplicate injection. C×3 pass.

## F. Consumer Failure

Scenario F: consumer hard-exits after DB commit checkpoint before ACK. Effect exists before
restart. Restart drains redelivery with one projection / total. F×3 pass.

Scenario E: safe duplicate delivery → `applied` then `duplicate`, total 1000. E×3 pass.  
Scenario D: unsafe consumer total 2000. D×3 pass.

## G. Operational Reliability

- Scenario G: two relays publish disjoint claims to completion. G×3 pass.
- Scenario H: 20-event backlog after simulated broker outage (closed port), then recovery. H×3 pass.
- Scenario I: unsupported `event_version=99` rejected to DLQ via `reject(requeue=False)`. I×3 pass.

## H. Metrics

Matrix JSON under `experiments/experiment_006/results/matrix/` records per-scenario evidence
including checkpoints, PIDs/exit codes (worker logs), queue/DLQ depths, and recovery timings.
Publisher confirms are not counted as consumer completions.

## I. Correctness

- One logical success event per payment transition under outbox mode.
- Safe consumer: one `financial_projections` row per payment/event.
- Accounting boundary preserved: projection ≠ Experiment 002 ledger.

## J. Quality Gates

Commands:

```bash
ruff check app consumer experiments/experiment_006 tests/test_experiment_006_*.py
mypy app/outbox consumer experiments/experiment_006
alembic current   # 006 (head)
pytest -q         # full suite, twice
python -m experiments.experiment_006.runner --repetitions 3
```

Matrix result: **27/27 passed** (scenarios A–I × 3).

Full pytest (twice):

- Run 1: **123 passed** in 42.85s
- Run 2: **123 passed** in 42.46s

Baseline before Experiment 006 was 99 passed; Experiment 006 added outbox/RabbitMQ/consumer coverage without regressing Experiments 001–005.

## K. Limitations

- Single-node classic RabbitMQ — not clustered HA durability proof.
- Lab crash model uses orchestrator-owned process exits and exception barriers.
- No CDC/Debezium comparison.
- No global ordering guarantee across aggregates.
- Consumer projection is reporting-only.

## L. Publication Claims

| Claim | Classification |
| --- | --- |
| Dual-write can lose events after commit | SUPPORTED |
| Outbox makes event intent durable with business commit | SUPPORTED |
| Publisher confirm ≠ consumer completion | SUPPORTED |
| Relay confirm-before-mark can cause republish | SUPPORTED |
| Safe consumer yields one effect under redelivery | SUPPORTED |
| Exactly-once network delivery | NOT SUPPORTED |
| Production multi-AZ broker durability | NOT SUPPORTED |
| Ordering across consumers/aggregates | NOT SUPPORTED / deferred |

## M. Verdict

**READY WITH QUALIFICATIONS**

Qualified by single-host broker topology, laboratory fault injection, and explicit
at-least-once (not exactly-once network) semantics.
