# Experiment 006 — Final Publication Evidence (Independent Audit)

**Experiment:** 006 — The Database Committed. The Event Was Lost. Nobody Noticed.  
**Audit role:** Independent Principal Distributed Systems / Staff Backend / SRE  
**Audit date:** 2026-12-03  
**Code mutation during audit:** none  
**New benchmarks during audit:** none  
**Commit/push:** none  

---

## 1. Executive Summary

Experiment 006 implements a real transactional outbox around payment `SUCCEEDED`, an independent RabbitMQ relay with publisher confirms, and an independent consumer projection database with atomic deduplication.

Independent verification against source, matrix JSON (`27/27 ok`), process logs, and a fresh quality-gate rerun supports the core workflow claims **with qualifications**:

- Direct publish after commit can lose the event (**Scenario A**).
- Outbox intent survives an application crash after commit (**Scenario B** durability only).
- A relay crash after broker confirm can produce a **second real queue-resident message** for the same logical `event_id` (**Scenario C**; `queue_depth=2`).
- A consumer crash after DB commit before ACK yields a second consumer process handling the same event as `duplicate` with one projection (**Scenario F**).
- Exactly-once **network** delivery, production broker HA, and cross-consumer ordering are **not** demonstrated.

**Verdict: GO WITH QUALIFICATIONS**

---

## 2. GO / NO-GO Verdict

| Decision | Result |
| --- | --- |
| Publication / experimental readiness | **GO WITH QUALIFICATIONS** |
| Claim “exactly-once delivery” | **NO-GO** (must not be published) |
| Claim “production RabbitMQ durability / clustering” | **NO-GO** |
| Claim “ordered delivery across consumers” | **NO-GO** |

### What must be stated with qualifications

1. Scenario **B** proves durable `PENDING` after crash; it does **not** continue through relay→broker→consumer in the same cell.
2. Scenario **C** proves duplicate **physical publication** via `queue_depth=2` and exit `77`; it does **not** run a consumer in-matrix, and claim-lease expiry is **forced** in the orchestrator.
3. Scenario **A** uses an in-process `RuntimeError` barrier, not a hard process exit (unlike C/F).
4. Scenario **H** proves outbox backlog→`PUBLISHED` recovery after a synthetic broker URL failure; it does **not** measure consumer projections.
5. Matrix top-level metrics fields are frequently `null`; strongest evidence lives under `evidence.*` and pilot logs.
6. Worktree remains **dirty** relative to `origin/main`; matrix `git_sha` is still baseline `204d745c…` because Exp006 is uncommitted.

---

## 3. Verified Architecture

### Environment facts (audit-time)

| Item | Value |
| --- | --- |
| Git SHA (`HEAD`) | `204d745c0057f41488dcf1f56458c032d2aff6fb` |
| Working tree | Dirty (Exp006 implementation + docs uncommitted; ~18 paths) |
| Python | 3.13.11 |
| FastAPI | 0.165.0 |
| SQLAlchemy | 2.1.9 |
| aio-pika | 9.6.2 |
| PostgreSQL | 17.11 |
| RabbitMQ | 4.0.9 (`rabbitmq:4.0-management`) |
| Alembic | `006 (head)` current and heads |
| Test env | Local Compose: `db` on `127.0.0.1:5434`, RabbitMQ `5672/15672`, provider spawned per matrix |

### Topology (from matrix evidence + `experiments/experiment_006/topology.py`)

| Setting | Observed |
| --- | --- |
| Exchange | `payments.events` topic, durable |
| Queue | `payments.succeeded`, **classic**, durable, DLX configured |
| DLX / DLQ | `payments.events.dlx` / `payments.succeeded.dlq` |
| Routing key | `payment.succeeded` |
| Publisher confirms | true |
| Mandatory publish | true |
| Persistent messages | `DeliveryMode.PERSISTENT` |
| Manual ACKs | true |
| Prefetch | `rabbitmq_prefetch` default 10 |
| HA claim in evidence | “single-node classic queue; not production-grade replicated durability” |

### Databases

| DB | Role |
| --- | --- |
| `experiments` | Transaction API + `outbox_events` |
| `experiments_provider` | Provider simulator |
| `experiments_consumer` | `processed_events`, `financial_projections`, `currency_totals` |

### Processes

Independently managed: API (or in-process payment service), relay worker(s), consumer worker(s), PostgreSQL, RabbitMQ.

---

## 4. Atomicity Evidence

### SUCCEEDED transition paths inspected

All success transitions funnel through `apply_provider_success` in `app/payments/service.py`:

| Path | Calls `apply_provider_success`? | Outbox enqueue? |
| --- | --- | --- |
| Immediate provider success (`execute_payment`) | Yes, same session before `session.commit()` | Yes when `payment_publication_mode != "direct"` and transition occurred |
| Blind retry / lookup-then-retry | Yes | Same rule |
| Reconciliation (`app/payments/reconciliation.py`) | Yes on single observed charge | Same rule |
| Already `SUCCEEDED` (idempotent observe / replay) | Early return | **No** new outbox row |
| `MANUAL_REVIEW` / discrepancy (multiple charges) | Does not call success transition | **No** `payment.succeeded` event |

No separate administrative “force SUCCEEDED” API was found.

### Same physical transaction?

```text
with SessionLocal() as session:
    apply_provider_success(...)   # mutates payment + enqueue_payment_succeeded(session, ...)
    complete_attempt(...)
    session.commit()              # single commit boundary
```

`enqueue_payment_succeeded` uses the **caller’s** SQLAlchemy session (`pg_insert` + `on_conflict_do_nothing` on `uq_outbox_logical_event`). It does not open/commit its own transaction.

**Rollback:** business transition + outbox insert share one commit when outbox mode is enabled.

**Rollback:** unit evidence in `tests/test_experiment_006_outbox.py::test_rollback_drops_payment_and_outbox` (code-backed; not a matrix cell).

### Logical identity

- Stable `event_id = uuid5(NAMESPACE_URL, f"eba.payment.succeeded:{payment_id}")`
- Unique constraint `(aggregate_type, aggregate_id, event_type)`
- Repeat success after terminal `SUCCEEDED` does not enqueue again

### Limitations

- Direct mode deliberately skips outbox (lab-only dual-write).
- Identical `event_id` with **conflicting payloads** is not integrity-checked at the consumer; uniqueness is by `event_id` only.

---

## 5. Direct-Publish Failure (Scenario A)

### Matrix (3/3 ok)

| Run ID | Payment ID | Status | Outbox | Queue | Projections | Crash flag | Prepared at (UTC) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A-6026eae5 | `bc6043b6-631f-4625-98ab-ca27ebf0c474` | SUCCEEDED | none | 0 | 0 | true | 2026-12-03T19:02:12.972Z |
| A-3107efc0 | `babeae4b-5024-4fd6-adff-d05379dcae1a` | SUCCEEDED | none | 0 | 0 | true | 2026-12-03T19:02:13.082Z |
| A-26c706a1 | `74af1061-25a0-4ad1-b296-9fe88e38da2d` | SUCCEEDED | none | 0 | 0 | true | 2026-12-03T19:02:13.166Z |

### Boundary verification

- Mode `PAYMENT_PUBLICATION_MODE=direct` skips outbox insert.
- After `session.commit()`, `crash_after="AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH"` raises `RuntimeError` **before** `publish_from_snapshot`.
- Observed: `SUCCEEDED`, no outbox, queue depth 0, no projection.

### Crash model qualification

Scenario A uses an **in-process exception barrier**, not `os._exit`. Process PID/exit codes are **N/A**. The checkpoint string matches the intended boundary (`AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH`).

### Restart recovery

**Not automatic.** With no outbox row and no broker message, restarting the application does not recreate the lost event. Recovery would require a new business transition or a manual republish tool (neither demonstrated).

**Strongest evidence:** payment committed + queue empty + outbox absent after intentional pre-publish crash.  
**Main limitation:** exception crash ≠ process death; no event_id recorded in matrix for A.

---

## 6. Outbox Recovery (Scenario B)

### Matrix (3/3 ok) — durability only

| Run ID | Outbox event ID | Payment | Outbox status | Crash after outbox commit |
| --- | --- | --- | --- | --- |
| B-4c366496 | `c0e6a942-7f4c-5f04-8f39-5492c0ef7e4c` | SUCCEEDED | PENDING | true |
| B-3c5ddfcb | `481b7c76-4fe1-5399-a62f-db866d81be5d` | SUCCEEDED | PENDING | true |
| B-b71abf24 | `ab7def74-d807-5b7a-8387-de91880a93c6` | SUCCEEDED | PENDING | true |

### Distinction required by audit

| Question | Scenario B answer |
| --- | --- |
| Payment + outbox commit atomically? | **Yes** (code path + surviving PENDING) |
| Crash after commit? | **Yes** (`RuntimeError` / `AFTER_OUTBOX_COMMIT`) |
| Outbox remains durable? | **Yes** (`PENDING`) |
| Relay restarts and publishes? | **Not in Scenario B** |
| Consumer receives / effect commits? | **Not in Scenario B** |
| Outbox reaches `PUBLISHED`? | **Not in Scenario B** |

End-to-end recovery after outbox survival is demonstrated across **other** cells (C/G/H/F), not inside B.

**Strongest evidence:** durable PENDING + SUCCEEDED after crash.  
**Main limitation:** durability ≠ recovery completeness in this cell.

---

## 7. Relay Duplicate-Publication Proof (Scenario C)

### Required sequence vs evidence

| Step | Evidence |
| --- | --- |
| 1. Relay A claims | Implied by publish+crash path; claim TX precedes publish in `relay.py` |
| 2. Relay A publishes | Checkpoint logged **after** successful publish path |
| 3. Positive publisher confirm | Publish returns confirmed before checkpoint; aio-pika confirms enabled |
| 4. Post-confirm checkpoint | Relay logs `AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE` |
| 5. Exit before PUBLISHED mark | `relay1_exit_code=77` (`CRASH_EXIT_CODE`); lab crash after checkpoint |
| 6. Outbox recoverable | Forced `claim_expires_at = now` then reclaim |
| 7. Relay B reclaim | `run_relay_once(owner=r2-…)` → `second_relay_published=1` |
| 8–9. Second real AMQP publish accepted | **`queue_depth=2`** after second publish (strongest broker-side signal) |
| 10. Same logical event ID | Single `event_id` throughout |
| 11. Consumer one effect | **Not executed in Scenario C** |

### Matrix C detail

| Run ID | Event ID | Relay1 exit | Attempts rows | Queue depth | Final outbox | second_relay_published |
| --- | --- | --- | --- | --- | --- | --- |
| C-a34c3c36 | `85f3dcb1-7dcc-5dba-be11-f8da530643b1` | 77 | 1 | **2** | PUBLISHED | 1 |
| C-21d13f37 | `cca0aa7a-f8b1-59aa-aa51-c56ee7824aa8` | 77 | 1 | **2** | PUBLISHED | 1 |
| C-78b81f7e | `392e70c1-f81a-5898-8c65-b91701ada1b5` | 77 | 1 | **2** | PUBLISHED | 1 |

### Process evidence (example C-a34c3c36)

```text
relay_start owner=r1-C-a34c3c36
exp006_checkpoint AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE
  event_id=85f3dcb1-7dcc-5dba-be11-f8da530643b1 pid=34375
exp006_lab_crash ... exit 77
```

### Qualifications (material)

1. **`publish_attempt_rows=1`** undercounts physical publishes: Relay A crashes before `record_publish_attempt`; only Relay B persists an attempt row. Do **not** treat attempt-table count as confirm count.
2. **Lease expiry is forced** by the scenario (`claim_expires_at = now`), not solely natural lease timeout.
3. Checkpoint file under `/tmp/eba-exp006/<run_id>/` is **overwritten** by Relay B’s confirm checkpoint (owner becomes `r2-…`). Prefer relay **logs** for Relay A PID evidence.
4. Broker-native delivery counters / management API publish history: **unavailable** in preserved matrix.
5. Consumer dedupe for these duplicates: proven in **E/F**, not in C.

**Strongest evidence:** exit 77 after post-confirm checkpoint + `queue_depth=2` for one logical `event_id`.  
**Main limitation:** no in-scenario consumer; artificial lease expiry; attempt table incomplete.

---

## 8. Consumer Broker-Redelivery Proof (Scenario F)

### Required sequence vs evidence

| Step | Evidence |
| --- | --- |
| 1. Consumer A real delivery | Separate process `consumer.main`; message from queue after relay |
| 2–4. Projection + processed-event one TX | `apply_safe` nested flush; `session.commit()` then checkpoint |
| 5. Post-commit checkpoint | Logs + JSON `AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK` |
| 6. Exit before ACK | `consumer1_exit=77`; crash before `message.ack()` |
| 7. Broker unacked recovery | Queue not drained until Consumer B; effect already present |
| 8. Consumer B receives again | Second process log + checkpoint `outcome=duplicate` |
| 9–10. Duplicate, no second effect | `effect_before_restart=1`, `effect_after_redelivery=1`, `currency_total=1000`, `queue_drained=true` |

### Matrix F detail

| Run ID | Event ID | C1 exit | Effect before | Effect after | Total | Queue drained |
| --- | --- | --- | --- | --- | --- | --- |
| F-d35177f5 | `94f1bc5f-8f93-5e7f-abbe-27d44751cc70` | 77 | 1 | 1 | 1000 | true |
| F-bda67fa6 | `1bf59236-fcf4-5e78-a184-0bbceea61e65` | 77 | 1 | 1 | 1000 | true |
| F-36fb4761 | `969d108f-6436-54bb-ba21-8234222cd89a` | 77 | 1 | 1 | 1000 | true |

### Process evidence (example F-d35177f5)

```text
c1 pid=34397: checkpoint AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK → lab_crash
external observe: effect_before_restart=1
c2 pid=34399: checkpoint outcome=duplicate (same event_id)
```

### Qualifications

- RabbitMQ `redelivered` flag is **not** recorded in matrix JSON/logs (consumer metrics table exists in schema but is not exported here).
- Delivery **counts** from the broker management API are **N/A**.
- Still: two distinct consumer PIDs + post-commit crash before ACK + second handler `duplicate` + unchanged projection is sufficient for **broker-driven redelivery under this lab**, not “handler called twice in-process.”

**Strongest evidence:** exit 77 after commit checkpoint; second worker `duplicate`; one projection.  
**Main limitation:** no broker delivery/redelivery counters in artifacts.

---

## 9. Consumer Atomicity Analysis

### Safe path

In one consumer DB transaction:

1. Insert `processed_events` (`event_id` PK)
2. Insert `financial_projections` (unique on `payment_id` and `source_event_id`)
3. Bump `currency_totals`
4. `flush` inside savepoint; `IntegrityError` → treat as duplicate
5. Outer `session.commit()` then ACK

### Concurrent / duplicate behavior

- Unique constraint on `event_id` coordinates concurrent workers.
- Scenario **E** (in-process double `handle_delivery`): `applied` then `duplicate`, projections=1, total=1000 (3/3).
- Scenario **D** unsafe baseline: total=2000, `update_count=2` (3/3) — duplicate business effect demonstrated.
- Scenario **F** shows duplicate path after real redelivery.

### Gaps

| Topic | Finding |
| --- | --- |
| Payload integrity for same `event_id` | **Not validated** — limitation |
| Stale aggregate versions | Metadata stored; no ordering enforcement |
| Concurrent multi-consumer stress beyond E/F | Partial (E in-process; F sequential workers) |
| ACK after duplicate | Consumer ACKs after rejected? No — rejects go DLQ; duplicates ACK |

---

## 10. RabbitMQ Routing and Durability Audit

| Property | Status |
| --- | --- |
| Durable exchange/queue | Declared durable; classic queue type |
| Persistent messages | Yes |
| Publisher confirms | Channel `publisher_confirms=True` |
| Mandatory + unroutable | Detected via `Basic.Return` / `DeliveryError` in publisher; covered by unit test |
| Confirm ≠ routed | Code distinguishes Return vs success; **do not** infer routing from confirm alone |
| Manual ACK | Consumer uses explicit `ack` / `reject(requeue=False)` |
| Prefetch | Configurable (default 10) |
| DLX/DLQ | Configured on primary queue |
| Clustering / multi-AZ | **Not claimed**; single-node Compose volume |
| Classic vs quorum | Classic only — weaker HA story than quorum |

---

## 11. DLQ Results (Scenario I)

| Run ID | DLQ count | Main queue | poison_routed_to_dlq |
| --- | --- | --- | --- |
| I-682adf4d | 1 | 0 | true |
| I-5c5a5b46 | 1 | 0 | true |
| I-e9b8db6b | 1 | 0 | true |

### Verification

- Unsupported `event_version=99` published to main routing key.
- Consumer validates → `rejected` → `reject(requeue=False)` → broker DLX routes to DLQ.
- No downstream projection expected/claimed for poison path.
- **Gap:** matrix JSON does **not** retain the poison `event_id` (traceability limited to scenario code / live broker inspection at run time).
- Transient retry republish uses `x-eba-attempts` with max attempts then DLQ — bounded; not exhaustively matrix-proven beyond poison path.

DLQ entry = unresolved operational work, **not** successful processing.

---

## 12. Broker Outage Recovery (Scenario H)

| Run ID | Events | Pending before | Outage error | Recovered | Recovery seconds |
| --- | --- | --- | --- | --- | --- |
| H-a71b709e | 20 | 20 | `AMQPConnectionError` to `127.0.0.1:15999` | true | 0.321 |
| H-f51e977c | 20 | 20 | same | true | 0.317 |
| H-b04c3469 | 20 | 20 | same | true | 0.323 |

### Recovery duration statistics (n=3)

| Metric | Value |
| --- | --- |
| Sample count | 3 |
| Mean | 0.320 s |
| Min | 0.317 s |
| Max | 0.323 s |
| Variability | Very low (~6 ms span) |

### What H does / does not prove

| Claim | Status |
| --- | --- |
| 20 outbox events committed before recovery | **Supported** (`pending_before_recovery=20`) |
| Broker unavailable condition | **Supported with qualifications** — synthetic closed port connect, not killing the live broker mid-flight |
| Publisher failures recorded in outbox attempt table | **Not shown** in matrix |
| All eligible events eventually `PUBLISHED` | **Supported** (`recovered` waits on `_all_published`) |
| Downstream projections created | **Not measured** (no consumer in H) |
| No duplicate downstream effects | **N/A** (no consumer) |
| Final backlog empty | Implied by all published; queue depth not recorded |

Timing is **wall-clock recovery wait** after starting a healthy-URL relay — real observation, not a configured sleep, but **not** per-event e2e latency and **not** p99-capable (n=3 cells of 20 events).

---

## 13. Complete 27-Run Evidence Table

Legend: **N/A** = not recorded in artifacts. Counts are **observed**, not expected defaults.

| Run ID | Sc | Rep | Payment ID | Event ID | Source | Outbox final | Pub attempts | Confirms | Broker deliveries | Redeliv | ACKs | Processed | Projections | Dup effects | DLQ | Quiescence | Recovery s | Fault checkpoint | Process exit |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A-6026eae5 | A | 1 | bc6043b6-… | N/A | SUCCEEDED | none | 0 | 0 | 0 (q=0) | N/A | N/A | 0 | 0 | 0 | N/A | lost-event steady | N/A | AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH | exception (no PID) |
| A-3107efc0 | A | 2 | babeae4b-… | N/A | SUCCEEDED | none | 0 | 0 | 0 | N/A | N/A | 0 | 0 | 0 | N/A | lost-event steady | N/A | same | exception |
| A-26c706a1 | A | 3 | 74af1061-… | N/A | SUCCEEDED | none | 0 | 0 | 0 | N/A | N/A | 0 | 0 | 0 | N/A | lost-event steady | N/A | same | exception |
| B-4c366496 | B | 1 | N/A | c0e6a942-… | SUCCEEDED | PENDING | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | durable pending | N/A | AFTER_OUTBOX_COMMIT | exception |
| B-3c5ddfcb | B | 2 | N/A | 481b7c76-… | SUCCEEDED | PENDING | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | durable pending | N/A | same | exception |
| B-b71abf24 | B | 3 | N/A | ab7def74-… | SUCCEEDED | PENDING | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | durable pending | N/A | same | exception |
| C-a34c3c36 | C | 1 | N/A | 85f3dcb1-… | SUCCEEDED | PUBLISHED | rows=1 (≥2 phys.) | N/A | qdepth=2 | N/A | N/A | N/A | N/A | N/A | N/A | published; msgs queued | N/A | AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE | relay pid≈34375 exit 77 |
| C-21d13f37 | C | 2 | N/A | cca0aa7a-… | SUCCEEDED | PUBLISHED | rows=1 | N/A | qdepth=2 | N/A | N/A | N/A | N/A | N/A | N/A | published; msgs queued | N/A | same | relay≈34382 / 77 |
| C-78b81f7e | C | 3 | N/A | 392e70c1-… | SUCCEEDED | PUBLISHED | rows=1 | N/A | qdepth=2 | N/A | N/A | N/A | N/A | N/A | N/A | published; msgs queued | N/A | same | relay≈34383 / 77 |
| D-0d894fe1 | D | 1 | N/A | N/A | SUCCEEDED | PUBLISHED* | N/A | N/A | N/A | N/A | N/A | N/A | N/A | **yes (total 2000)** | N/A | unsafe dup shown | N/A | in-process double handle | N/A |
| D-be77ced4 | D | 2 | N/A | N/A | SUCCEEDED | PUBLISHED* | N/A | N/A | N/A | N/A | N/A | N/A | N/A | yes (2000) | N/A | same | N/A | same | N/A |
| D-e5b6b57a | D | 3 | N/A | N/A | SUCCEEDED | PUBLISHED* | N/A | N/A | N/A | N/A | N/A | N/A | N/A | yes (2000) | N/A | same | N/A | same | N/A |
| E-9e397734 | E | 1 | N/A | N/A | SUCCEEDED | PUBLISHED* | N/A | N/A | N/A | N/A | N/A | ≥1 | 1 | 0 (total 1000) | N/A | one effect | N/A | in-process double handle | N/A |
| E-05051b27 | E | 2 | N/A | N/A | SUCCEEDED | PUBLISHED* | N/A | N/A | N/A | N/A | N/A | ≥1 | 1 | 0 | N/A | one effect | N/A | same | N/A |
| E-db2e7a5c | E | 3 | N/A | N/A | SUCCEEDED | PUBLISHED* | N/A | N/A | N/A | N/A | N/A | ≥1 | 1 | 0 | N/A | one effect | N/A | same | N/A |
| F-d35177f5 | F | 1 | N/A | 94f1bc5f-… | SUCCEEDED | PUBLISHED* | N/A | N/A | N/A | inferred | N/A | yes | 1 | 0 | N/A | drained | N/A | AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK | c1≈34397/77; c2≈34399 |
| F-bda67fa6 | F | 2 | N/A | 1bf59236-… | SUCCEEDED | PUBLISHED* | N/A | N/A | N/A | inferred | N/A | yes | 1 | 0 | N/A | drained | N/A | same | c1≈34455/77; c2≈34456 |
| F-36fb4761 | F | 3 | N/A | 969d108f-… | SUCCEEDED | PUBLISHED* | N/A | N/A | N/A | inferred | N/A | yes | 1 | 0 | N/A | drained | N/A | same | c1≈34519/77; c2≈34520 |
| G-72cba711 | G | 1 | N/A (6 pays) | N/A | SUCCEEDED×6 | PUBLISHED×6 | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | all published; live_dup_claims=0 | N/A | concurrent relays | N/A |
| G-51a2ea4b | G | 2 | N/A | N/A | SUCCEEDED×6 | PUBLISHED×6 | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | same | N/A | same | N/A |
| G-c376e5d0 | G | 3 | N/A | N/A | SUCCEEDED×6 | PUBLISHED×6 | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | same | N/A | same | N/A |
| H-a71b709e | H | 1 | N/A (20) | N/A | SUCCEEDED×20 | PUBLISHED×20† | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | recovered | 0.321 | broker URL outage | N/A |
| H-f51e977c | H | 2 | N/A | N/A | SUCCEEDED×20 | PUBLISHED×20† | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | recovered | 0.317 | same | N/A |
| H-b04c3469 | H | 3 | N/A | N/A | SUCCEEDED×20 | PUBLISHED×20† | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | recovered | 0.323 | same | N/A |
| I-682adf4d | I | 1 | N/A | N/A (not in JSON) | N/A | N/A | 1 poison pub | N/A | main=0 | N/A | N/A | 0 | 0 | 0 | **1** | DLQ resident | N/A | unsupported v99 | consumer reject |
| I-5c5a5b46 | I | 2 | N/A | N/A | N/A | N/A | 1 poison pub | N/A | main=0 | N/A | N/A | 0 | 0 | 0 | 1 | DLQ resident | N/A | same | same |
| I-e9b8db6b | I | 3 | N/A | N/A | N/A | N/A | 1 poison pub | N/A | main=0 | N/A | N/A | 0 | 0 | 0 | 1 | DLQ resident | N/A | same | same |

\*Outbox `PUBLISHED` inferred from successful `run_relay_once` in scenario code; not always echoed in JSON.  
†H recovery asserts all outbox rows `PUBLISHED`.

### Per-scenario strength / limitation

| Sc | Strongest evidence | Main limitation |
| --- | --- | --- |
| A | SUCCEEDED + empty queue + no outbox | Exception crash; no event_id; no process exit |
| B | PENDING survives crash | No relay/consumer continuation |
| C | exit 77 + queue_depth 2 | Forced lease; no consumer; attempt rows undercount |
| D | total 2000 | In-process handler, not broker |
| E | total 1000 / 1 projection | In-process handler, not broker |
| F | two PIDs; duplicate after crash; one effect | No broker delivery counters / redelivered flag |
| G | 6/6 published; 0 live duplicate claims | No per-owner claim timeline in JSON |
| H | 20 pending → recovered ~0.32s | Synthetic outage URL; no consumer effects |
| I | DLQ depth 1 | Poison event_id missing from JSON |

---

## 14. Actual Metrics and Limitations

### Observed

| Metric | Observation |
| --- | --- |
| Logical vs physical (C) | 1 logical event_id; ≥2 physical queue messages |
| Publish attempt rows (C) | 1 (incomplete vs physical) |
| H recovery duration | 0.317–0.323 s (n=3) |
| Consumer duplicate detection (F c2) | checkpoint `outcome=duplicate` |
| DLQ count (I) | 1 per run |

### Unavailable / not publishable as percentiles

| Metric | Status |
| --- | --- |
| Outbox commit→confirm latency series | N/A (no sample array) |
| Broker delivery→consumer commit latency | N/A |
| End-to-end p50/p95/p99 | **Do not publish** — insufficient labeled samples |
| Broker-accepted publication counters | N/A (no management export) |
| Consumer ACK timing series | N/A |

Matrix top-level fields (`publish_attempts`, `publisher_confirms`, `total_deliveries`, etc.) are often `null` even when nested `evidence` has partial data — treat nested evidence + logs as authoritative.

---

## 15. Cross-Experiment Regression Results

Independent full suite (audit rerun):

```text
123 passed  (run 1, 42.83s)
123 passed  (run 2, 42.39s)
```

Includes Experiments 001–005 plus 24 Exp006 tests (`-m rabbitmq` → 18 collected; not skipped when broker up).

### Payment success → events (regression-sensitive)

- `apply_provider_success` early-return on already `SUCCEEDED` → **no second logical event**.
- Multiple external charges → `MANUAL_REVIEW` / discrepancy path → **no extra PaymentSucceeded** for duplicate unsafe charges.
- Reconciliation success uses the same enqueue helper → one logical event via unique constraint.
- Exp005 lease / UNKNOWN / discrepancy semantics remain in `app/payments/*` and continue to pass under the combined suite.

---

## 16. Publication-Safe Claims

| # | Statement | Classification | Evidence / counterevidence |
| --- | --- | --- | --- |
| 1 | A committed payment can lose its event under direct publish | **SUPPORTED** | A×3: SUCCEEDED, no outbox, q=0, no projection |
| 2 | Transactional Outbox atomically persists payment success and event intent | **SUPPORTED** | Same-session enqueue+commit; B PENDING+SUCCEEDED; unit rollback test |
| 3 | Outbox events survive application crashes | **SUPPORTED WITH QUALIFICATIONS** | B proves durable PENDING; crash is exception barrier |
| 4 | Publisher confirmation does not prove consumer completion | **SUPPORTED** | Architecture + C leaves messages unconsumed; ADR |
| 5 | Relay crash after confirmation can cause repeated real broker publications | **SUPPORTED WITH QUALIFICATIONS** | C: exit 77 + qdepth=2; lease forced; attempt rows=1 |
| 6 | RabbitMQ can redeliver an unacked message after consumer failure | **SUPPORTED WITH QUALIFICATIONS** | F: second process duplicate after exit 77; redelivered flag N/A |
| 7 | Durable dedupe prevents duplicate business effects (tested conditions) | **SUPPORTED** | E+F: one projection / total 1000 |
| 8 | Deduplication and business-effect persistence are atomic | **SUPPORTED** | `apply_safe` single commit; IntegrityError→duplicate |
| 9 | Multiple relays safely coordinate outbox claims | **SUPPORTED WITH QUALIFICATIONS** | G: 6/6 published, 0 live duplicate claims; no deep claim audit trail |
| 10 | Broker outages cause measurable backlog that can recover | **SUPPORTED WITH QUALIFICATIONS** | H: 20 pending→recovered; outage is bad URL, not live broker kill; no consumer |
| 11 | Unsupported event versions reach the DLQ | **SUPPORTED WITH QUALIFICATIONS** | I: dlq_count=1; event_id not in JSON |
| 12 | Outbox guarantees exactly-once message delivery | **NOT SUPPORTED** | C qdepth=2; at-least-once by design |
| 13 | Experiment proves production-grade RabbitMQ durability | **NOT SUPPORTED** | Single-node classic queue |
| 14 | Experiment proves ordered delivery across consumers | **NOT SUPPORTED** | Not tested / not claimed in ADR |

---

## 17. Risks Requiring Remediation (Documentation / Evidence Hygiene)

These are **evidence and operational gaps**, not instructions to change application code in this audit:

1. **Scenario B naming/docs** should not imply full recovery when only PENDING survival is measured.
2. **Scenario C** should record Relay A PID, both confirm milestones, and preferably consume+dedupe in the same cell; avoid overwriting checkpoint files; prefer natural lease wait or record forced-expiry explicitly.
3. **Export broker metrics** (queue message stats, `redelivered`, delivery tags) into matrix JSON.
4. **Scenario H** should either start consumers and reconcile projections or explicitly scope claims to outbox publication recovery only.
5. **Scenario A/I** should persist `event_id` in JSON for audit traceability.
6. **Payload integrity**: same `event_id` with divergent payload is currently treated as ordinary duplicate — document or harden later.
7. **Commit Exp006** before treating `git_sha` in matrix as an implementation fingerprint (currently baseline SHA + dirty tree).
8. Do not publish p99 / HA / exactly-once network claims from this evidence set.

---

## 18. Reproduction Commands

```bash
cd /Users/renandeocleciano/Projetos/engineering-beyond-assumptions
docker compose up -d db rabbitmq
export DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments
.venv/bin/alembic upgrade head
.venv/bin/python -m provider.bootstrap
.venv/bin/python -m consumer.bootstrap

# Quality gates (audit-verified 2026-12-03)
.venv/bin/ruff check app consumer experiments/experiment_006 tests/test_experiment_006_*.py
.venv/bin/mypy app/outbox consumer experiments/experiment_006
.venv/bin/alembic current   # expect 006 (head)
.venv/bin/pytest -q
.venv/bin/pytest -q

# Matrix (requires live provider; see runner/tests for port selection)
# Historical evidence: experiments/experiment_006/results/matrix/ (27/27 ok)
```

Pilot logs: `experiments/experiment_006/results/pilot/`  
Checkpoints (host ephemeral): `/tmp/eba-exp006/<run_id>/`  
ADR: `docs/adr/0007-transactional-outbox-at-least-once-delivery.md`  
Prior self-report (not sole authority): `docs/experiment-006-technical-evidence-report.md`

---

## Audit Quality Gates (Independent Rerun)

| Gate | Result |
| --- | --- |
| Ruff | All checks passed |
| Mypy (`app/outbox`, `consumer`, `experiments/experiment_006`) | Success |
| Alembic current/heads | `006` / `006` |
| Pytest run 1 | **123 passed** (42.83s) |
| Pytest run 2 | **123 passed** (42.39s) |
| RabbitMQ-marked tests collected | **18** (not silently deselected when marker used) |
| Exp006 test modules collected | **24** |
| Matrix historical | **27/27 passed** |

---

## Final Engineering Judgment

The experiment **does** demonstrate the independent boundaries that matter: commit-without-publish loss, outbox intent durability, confirm-before-mark republish into a real queue, and one downstream reporting effect under crash-before-ACK redelivery.

It does **not** demonstrate exactly-once network delivery, production broker durability, or global ordering. Several matrix cells prove a **subset** of the narrative that the original technical report sometimes states more broadly (especially B recovery and C consumer completion).

**GO WITH QUALIFICATIONS** — publishable only with the claim table and limitations above.

Engineering Beyond Assumptions.  
**Real systems. Reproducible failures. Measured trade-offs.**
