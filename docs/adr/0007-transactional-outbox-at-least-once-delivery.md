# ADR 0007 — Transactional Outbox and At-Least-Once Delivery

**Status:** Accepted (Experiment 006)

**Date:** 2026-12-03

## Context

Experiment 005 made local payment success durable around an unreliable provider HTTP boundary.
Experiment 006 asks the next question: after `PaymentOperation` reaches `SUCCEEDED`, how do we
publish a business event without losing it between PostgreSQL commit and broker acceptance, and
how do we keep downstream effects unique under redelivery?

## Decision

1. **Reject dual-write as the default.** Committing payment success and then publishing to RabbitMQ
   allows a crash window where the database is durable and the event is permanently missing.
2. **Use a transactional outbox.** Insert `outbox_events` in the same PostgreSQL transaction that
   transitions the payment to `SUCCEEDED`. Publication intent and business state commit together.
3. **Relay with short claims.** An independent relay claims rows with `FOR UPDATE SKIP LOCKED`,
   publishes with publisher confirms + mandatory routing, then conditionally marks `PUBLISHED`.
   Claims use leases so abandoned workers can be recovered.
4. **Treat broker confirms as publication milestones, not consumer completion.**
5. **Consumer ACK only after atomic local commit.** Processed-event identity and projection mutate
   in one consumer-database transaction. Manual ACK follows commit. Crash before ACK causes
   broker redelivery; dedupe prevents a second effect.
6. **Poison / unsupported messages go to a DLQ** via `reject(requeue=False)` against a queue with
   dead-letter exchange configuration. DLQ entries are unresolved operational work, not business
   completion.

## Consequences

### Positive

- Crash after payment/outbox commit leaves a durable pending event.
- Relay recovery can republish the same logical `event_id`.
- Safe consumers apply one financial reporting projection per event identity.

### Negative / limitations

- At-least-once delivery is required; exactly-once network delivery is not claimed.
- Duplicate physical publications remain possible around confirm-before-mark crashes.
- Single-node classic RabbitMQ does not prove clustered durability or HA.
- Consumer projection is **not** Experiment 002 ledger settlement.
- Ordering across aggregates is not guaranteed.

## Alternatives considered

- **CDC / Debezium:** deferred; polling outbox keeps the experiment scoped.
- **Kafka / Redis / Temporal / Celery:** explicitly excluded from Experiment 006.
- **2PC across PostgreSQL and RabbitMQ:** rejected as operationally heavy and unnecessary if
  outbox + idempotent consumer are implemented correctly.
