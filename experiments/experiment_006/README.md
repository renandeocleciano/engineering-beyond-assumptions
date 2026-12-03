# Experiment 006 — Transactional Outbox and At-Least-Once Delivery

**Status:** Recorded (READY WITH QUALIFICATIONS)

## 1. Research question

Can a database transaction commit successfully while its corresponding business event is lost?
Does a transactional outbox close that atomicity gap without a distributed transaction? Can we
still get duplicate broker deliveries, and can a consumer still apply the downstream effect once?

## 2. Hypotheses

1. **Transactional Outbox** closes the atomicity gap between business-state persistence and
   event-intent persistence, but does **not** eliminate duplicate delivery.
2. A consumer must coordinate its deduplication record and business-state mutation **atomically**
   to prevent duplicate downstream effects.

## 3. Architecture

```text
Transaction API ──► PostgreSQL (PaymentOperation + OutboxEvent) ──► Outbox Relay
                                                                      │
                                                                      ▼
                                                                   RabbitMQ
                                                                      │
                                                                      ▼
                                                         Consumer DB (ProcessedEvent
                                                         + FinancialProjection)
```

Processes are independently managed: API, relay worker(s), consumer worker(s), PostgreSQL,
and RabbitMQ.

## 4. Event contract

`payment.succeeded` v1 envelope fields: `event_id`, `event_type`, `event_version`,
`aggregate_id`, `aggregate_version`, `occurred_at`, `correlation_id`, `causation_id`, `payload`.

Logical identity is stable per payment (`uuid5`). Unsupported versions and invalid schemas are
rejected to the DLQ.

## 5. Outbox schema

Table `outbox_events` with statuses `PENDING | CLAIMED | PUBLISHED | RETRY_PENDING | FAILED`,
lease fields, and uniqueness on `(aggregate_type, aggregate_id, event_type)`.

`PUBLISHED` means the relay recorded a broker confirm locally. It does **not** mean the consumer
finished.

## 6. Relay behavior

Poll → `FOR UPDATE SKIP LOCKED` claim → publish (confirms + mandatory) → conditional
`PUBLISHED` mark owned by the claim owner. Expired claims are recoverable and may republish.

## 7. RabbitMQ topology

- Exchange `payments.events` (topic, durable)
- Queue `payments.succeeded` (classic, durable, DLX configured)
- DLX/DLQ pair for poison / unsupported messages
- Publisher confirms, persistent messages, manual ACKs
- Single-node lab broker — not production HA proof

## 8. Consumer model

Independent `experiments_consumer` database. Safe mode inserts `processed_events` +
`financial_projections` (+ currency totals) atomically. Unsafe lab mode increments totals without
dedupe. ACK only after commit.

## 9. Fault injection

Laboratory barriers (disabled by default):

- `AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH`
- `AFTER_OUTBOX_COMMIT`
- `BEFORE_BROKER_PUBLISH`
- `AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE`
- `AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK`
- `DURING_CONSUMER_PROCESSING`

Workers use hard `os._exit` when crash env is set. In-process tests use exception barriers.

## 10. Scenarios

| ID | Strategy | Failure |
| --- | --- | --- |
| A | Direct publish | Crash after payment commit → lost event |
| B | Outbox | Crash after commit → durable pending |
| C | Relay | Crash after confirm → duplicate publish path |
| D | Unsafe consumer | Duplicate delivery → duplicated total |
| E | Safe consumer | Duplicate delivery → one effect |
| F | Safe consumer | Crash after DB commit → broker redelivery, one effect |
| G | Multiple relays | Concurrent claims / publish progress |
| H | Broker outage | Backlog then recovery |
| I | Poison message | Unsupported version → DLQ |

## 11. Reproduction

```bash
docker compose up -d db rabbitmq
export DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments
alembic upgrade head
python -m provider.bootstrap
python -m consumer.bootstrap
pytest -q tests/test_experiment_006_*.py
python -m experiments.experiment_006.runner --scenarios A,B,C,D,E,F,G,H,I --repetitions 3
```

Requires a live provider simulator for scenarios that call `execute_payment` (tests start one).

## 12. Metrics definitions

Distinguish: business transitions, outbox commits, publish attempts, broker confirms,
deliveries/redeliveries, consumer effects, DLQ depth, unresolved outbox rows. Confirms ≠ consumer
completion.

## 13. Financial invariants

One logical success event per payment transition. Safe consumer: one projection row / event.
Reporting projection is **not** Experiment 002 ledger settlement.

## 14. Known limitations

Single-host Compose, classic queues, no multi-AZ broker proof, lab crash model, no CDC comparison,
no global ordering guarantee.

## 15. Future work

Experiment 007+ may cover DLQ replay frameworks, CDC outbox, quorum queues / clustered brokers,
and stricter ordering policies.
