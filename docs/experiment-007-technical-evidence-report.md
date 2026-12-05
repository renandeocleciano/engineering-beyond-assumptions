# Experiment 007 — Technical Evidence Report

**Date:** 2026-12-05  
**Repository SHA (matrix run base):** `7f48807cfe787ee6d3823589acf6e93b15c04aaf` (working tree dirty with Exp007 implementation)  
**Verdict:** READY WITH QUALIFICATIONS

## A. Executive Summary

Experiment 007 extended the Exp001–006 financial Transaction API with an independent
downstream Financial Operations HTTP service, durable retry scheduling, local Circuit
Breakers, optional coordinated HALF_OPEN probe leases, bulkheads, and a scoped recovery
controller. Strategy matrix A–H (3 repetitions) measured attempt amplification separately
from logical completions. Immediate retry amplified HTTP ≈5× with 0 completions under the
configured outage+budget. Local breakers completed all offered operations at ≈1.25×
amplification. Blind replay amplified unhealthy traffic; controlled replay gated on readiness.

## B. Environment and Architecture

| Component | Version / note |
| --- | --- |
| Python | 3.13.11 |
| FastAPI | 0.165.0 |
| SQLAlchemy | 2.1.9 |
| Alembic head | `006` |
| PostgreSQL | 17.x (lab on `localhost:5434`) |
| RabbitMQ | 4.0.x |
| aio-pika | 9.6.2 |
| Databases | `experiments`, `experiments_provider`, `experiments_consumer`, `experiments_downstream` |

Topology: API → outbox → RabbitMQ → consumer pipeline → downstream HTTP → independent DB.
Cross-DB writes during normal business flow are forbidden; reconciliation is read-only.

## C. Retry Amplification

Scenario **A** (`immediate_retry`): amplification **5.0** across 3 reps; completed **0/12**.
Retries consumed the per-operation budget while downstream was unavailable. Supports H1 for
this configuration: extra attempts did not produce useful business completions.

## D. Backoff Comparison

Scenario **B** (`backoff` + full jitter): amplification **4.92–5.0**; completed **2–5/12**.
Spreading attempts left residual budget into recovery. Completion latency/recovery window
remains longer than breaker-protected cells. Supports H2 with qualifications (same offered
ops; not a universal optimality claim).

## E. Circuit Breaker Behavior

Scenarios **C/D**: amplification **1.25**; completed **12/12**. Local rejections deferred
work into durable schedules without consuming HTTP attempt budget. OPEN did not discard
messages. Supports H3 for reduced downstream pressure; recovery detection timing depends
on `open_seconds` / half-open settings.

## F. Half-Open Storm

Scenario **G** (4 local breakers): completed **16/16**, amplification **1.75**. Peak
downstream concurrency stayed within lab capacity after recovery. A destructive half-open
overload was **not** strongly observed at this worker/capacity pairing.

## G. Coordinated Recovery

Scenario **H** (coordinated probe leases): completed **16/16**, amplification **1.75** —
numerically similar to G in this lab. Coordination benefit is **INCONCLUSIVE** here;
mechanism exists and is tested, but the workload did not differentiate outcomes.

## H. DLQ Replay

- **E (blind):** amplification **3.5**, completed **0** while downstream remained unhealthy.
  HTTP attempts rose without business completion; duplicate effects **0** (idempotent ops).
- **F (controlled):** rejected replay while unhealthy; after healthy phase, authorized
  replays completed (**3** completions measured in cells). Supports H5/H6 with qualifications.

## I. Business Correctness

Independent reconciliation compared operation IDs against downstream effects and consumer
retry state. Matrix cells reported `duplicate_business_effects = 0`. Exhausted/parked rows
remained visible. Empty queues were not treated as completion.

## J. Unknown Outcomes

Commit-then-timeout is supported by the downstream fault engine and consumer path:
timeouts mark `UNKNOWN` and lookup-by-`operation_id` before treating as definitive failure.
Unit/integration coverage exercises persistence after commit-then-timeout.

## K. Supplemental Aggregate-Version Scenario

`enforce_aggregate_order` can park version≥3 gaps in `aggregate_gap_blocks` without blocking
unrelated aggregates. Narrow scope only; ordering guarantees are **not** claimed. Deferred
to Experiment 008 candidates.

## L. Performance

Workload: offered 12 (A–D) or 16 (G–H) logical ops; phased unavailable → recovering → healthy.
Results under `experiments/experiment_007/results/matrix/`. Variability across 3 reps was
low for breaker cells; backoff completions varied 2–5.

## M. Quality Gates

Commands and results (2026-12-05):

```text
ruff check app consumer downstream experiments/experiment_007 tests/test_experiment_007_*.py
  → All checks passed
mypy app consumer downstream experiments/experiment_007
  → Success: no issues found in 67 source files
alembic heads
  → 006 (head)
pytest -q
  → 143 passed (run 1)
pytest -q
  → 143 passed (run 2)
python -m experiments.experiment_007.runner --scenarios A,B,C,D,E,F,G,H --repetitions 3
  → 24/24 matrix cells ok
```

Exp007-focused tests cover breaker state machine, durable retry, downstream HTTP, replay
ownership, and scenario smoke (A/B/C/E/F).

## N. Limitations

- Single-host Colima/Docker lab; not multi-AZ HA.
- Classic RabbitMQ queues; quorum delivery limits not proven.
- Downstream is a simulator (reporting effect), not real settlement.
- G vs H differentiation inconclusive under chosen capacity.
- Scenario A zero-completion outcome is configuration-sensitive (budget vs outage drain).

## O. Publication Claim Assessment

| Claim | Classification |
| --- | --- |
| Immediate retries can amplify HTTP without useful completions | SUPPORTED |
| Backoff can preserve some recovery completions vs immediate under same outage | SUPPORTED WITH QUALIFICATIONS |
| Local CB reduces downstream HTTP pressure while preserving recoverable work | SUPPORTED |
| Independent HALF_OPEN storms overload recovery | INCONCLUSIVE (this lab) |
| Coordinated probes improve recovery vs local | INCONCLUSIVE (this lab) |
| Blind replay can amplify unhealthy demand | SUPPORTED |
| Controlled replay can gate on readiness | SUPPORTED WITH QUALIFICATIONS |
| Downstream idempotency prevents duplicate effects under retry/replay | SUPPORTED |
| Empty queue ⇒ business complete | NOT SUPPORTED (explicitly rejected) |

## P. Verdict

**READY WITH QUALIFICATIONS**

Implementation and matrix evidence exist; claims stay within measured scope. Do not publish
HALF_OPEN storm or coordination superiority claims without a workload that differentiates
G vs H. Do not commit/push without authorization; LinkedIn article deferred.
