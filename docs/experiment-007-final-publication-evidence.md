# Experiment 007 — Independent Recovery Reliability and Publication Evidence Audit

**Auditor role:** Principal Distributed Systems / Reliability / Performance Reviewer  
**Date:** 2026-12-05  
**Repository:** `/Users/renandeocleciano/Projetos/engineering-beyond-assumptions`  
**Experiment:** 007 — The Service Was Down. Our Retries Made Sure It Stayed Down.

**Method:** Read-only inspection of implementation, tests, ADR, technical report, and raw
matrix JSON. Independent quality-gate re-runs. No application code changes. No result
rewrites. No commit/push.

---

## Executive Summary

Experiment 007 implements a real independent downstream HTTP service, durable retry
scheduling, a local Circuit Breaker, optional PostgreSQL probe leases, bulkheads, and a
scoped recovery controller. The recorded matrix (24 cells) is largely **internally
consistent** with downstream-observed HTTP metrics and reconciliation classes.

The strongest publication-safe findings are:

1. Immediate retry can amplify real downstream HTTP (~5×) and still leave all logical
   operations **EXHAUSTED** with **zero** downstream effects (A).
2. Local Circuit Breakers can cut real HTTP pressure (~1.25×) while completing all offered
   operations under the same phased outage/recovery window (C/D).
3. Blind “replay” against an unhealthy dependency can increase HTTP without completions (E).
4. Controlled replay can reject while unhealthy and complete authorized ops after readiness (F).

Critical qualifications that limit publication:

- Matrix A–H primarily exercises an **in-process** `process_payment_succeeded` path against a
  live downstream process — **not** the full RabbitMQ consumer worker path for those cells.
- Scenarios G/H “four workers” are **in-process owner labels**, not four OS processes. Peak
  downstream concurrency is **1**. Retry drain uses only `owners[0]`. G and H are
  **not distinguishable** treatments in the recorded matrix.
- Scenarios E/F use a **PostgreSQL parking abstraction** (`retry_work` PARKED), not verified
  physical RabbitMQ DLQ delivery for those cells.
- Exp007 crash barriers exist in code; matrix cells do **not** demonstrate hard-process exits
  on the Exp007 pipeline. Broker ACK safety for Exp007 inherits Exp006 tests more than it
  proves new crash windows.

**Verdict: GO WITH QUALIFICATIONS** for publication of the narrow, measured claims below.
**NO-GO** for half-open storm, coordinated-admission superiority, production-grade resilience,
or universally optimal breaker/retry parameters.

---

## GO / NO-GO Verdict

| Scope | Decision |
| --- | --- |
| Publish measured A/B amplification vs completion contrast | **GO WITH QUALIFICATIONS** |
| Publish C/D breaker HTTP reduction + full completion | **GO WITH QUALIFICATIONS** |
| Publish E blind amplification / F controlled gating | **GO WITH QUALIFICATIONS** |
| Publish G half-open recovery storm | **NO-GO** (INCONCLUSIVE / not demonstrated) |
| Publish H coordinated admission improvement | **NO-GO** (INCONCLUSIVE / not differentiated) |
| Publish production-grade resilience / optimal params | **NO-GO** |
| Overall technical-report readiness | **GO WITH QUALIFICATIONS** (aligns with report’s own caution on G/H) |

---

## 1. Repository and Environment

| Item | Observed |
| --- | --- |
| Git SHA (HEAD) | `7f48807cfe787ee6d3823589acf6e93b15c04aaf` |
| Working tree | **Dirty** — Exp007 implementation + docs uncommitted; Exp006 scenario env hardening also modified |
| Matrix artifact SHA field | Same base SHA; `working_tree_dirty: true` |
| Python | 3.13.11 |
| FastAPI / SQLAlchemy / aio-pika | 0.165.0 / 2.1.9 / 9.6.2 |
| Alembic head | `006` (no Exp007 migration; consumer/downstream schema via `create_all`) |
| PostgreSQL | 17.11 |
| RabbitMQ | 4.0.9 |
| Databases | `experiments`, `experiments_provider`, `experiments_consumer`, `experiments_downstream` |

Report vs artifacts: headline A/B/C/D/E/F/G/H numbers match raw `results/matrix/*.json`.
Independent quality gates (this audit): ruff clean; mypy clean (67 files); alembic `006`;
pytest **143 passed** (run 1) and **143 passed** (run 2). No skipped tests in either summary.

---

## 2. Verified Architecture and Process Boundaries

```text
Payment/outbox (experiments) ──► [matrix: often bypassed]
Consumer pipeline (in-process) ──HTTP──► Downstream FastAPI (separate process)
                                         └── PostgreSQL experiments_downstream
Consumer retry_work / replay_auth / probe_leases ──► experiments_consumer
```

**Confirmed independent downstream:** `downstream/` FastAPI with own DB URL, bootstrap, fault
engine, and metrics. Capacity/503/unavailable enforced in that process (`decide_fault` + gate).

**Matrix process boundary gap:** A–H cells call `process_payment_succeeded` directly after
creating payment envelopes. `start_exp007_consumer` / RabbitMQ worker exist but are **not**
what produced the recorded matrix JSON. Downstream HTTP is real; broker delivery for matrix
cells is not.

---

## 3. Exact A–H Evidence Table (All 24 Cells)

Amplification = `downstream.total_http_requests / offered`.  
Completions = reconciliation class `COMPLETED` (requires downstream effect; see §10).

| Cell | Strategy | Offered | Completed | Unresolved | HTTP | Amp | 503 | Peak conc | Breaker rej | Exhausted | Downstream effects | Dup effects |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A-r1 | immediate_retry | 12 | 0 | 12 | 60 | 5.0 | 60 | 1 | 0 | 12 | 0 | 0 |
| A-r2 | immediate_retry | 12 | 0 | 12 | 60 | 5.0 | 60 | 1 | 0 | 12 | 0 | 0 |
| A-r3 | immediate_retry | 12 | 0 | 12 | 60 | 5.0 | 60 | 1 | 0 | 12 | 0 | 0 |
| B-r1 | backoff | 12 | 4 | 8 | 60 | 5.0 | 56 | 1 | 0 | 8 | 4 | 0 |
| B-r2 | backoff | 12 | 2 | 10 | 59 | 4.9167 | 57 | 1 | 0 | 10 | 2 | 0 |
| B-r3 | backoff | 12 | 5 | 7 | 60 | 5.0 | 55 | 1 | 0 | 7 | 5 | 0 |
| C-r1 | breaker | 12 | 12 | 0 | 15 | 1.25 | 3 | 1 | 12 | 0 | 12 | 0 |
| C-r2 | breaker | 12 | 12 | 0 | 15 | 1.25 | 3 | 1 | 12 | 0 | 12 | 0 |
| C-r3 | breaker | 12 | 12 | 0 | 15 | 1.25 | 3 | 1 | 12 | 0 | 12 | 0 |
| D-r1 | breaker_budget | 12 | 12 | 0 | 15 | 1.25 | 3 | 1 | 12 | 0 | 12 | 0 |
| D-r2 | breaker_budget | 12 | 12 | 0 | 15 | 1.25 | 3 | 1 | 12 | 0 | 12 | 0 |
| D-r3 | breaker_budget | 12 | 12 | 0 | 15 | 1.25 | 3 | 1 | 12 | 0 | 12 | 0 |
| E-r1 | blind_replay | 6 | 0 | 6 | 21 | 3.5 | 21 | 1 | 0 | (3 EXH + 3 PARKED) | 0 | 0 |
| E-r2 | blind_replay | 6 | 0 | 6 | 21 | 3.5 | 21 | 1 | 0 | same pattern | 0 | 0 |
| E-r3 | blind_replay | 6 | 0 | 6 | 21 | 3.5 | 21 | 1 | 0 | same pattern | 0 | 0 |
| F-r1 | controlled_replay | 6 | 3 | 3 | 9 | 1.5 | 6 | 1 | 0 | 3 PARKED remain | 3 | 0 |
| F-r2 | controlled_replay | 6 | 3 | 3 | 9 | 1.5 | 6 | 1 | 0 | 3 PARKED remain | 3 | 0 |
| F-r3 | controlled_replay | 6 | 3 | 3 | 9 | 1.5 | 6 | 1 | 0 | 3 PARKED remain | 3 | 0 |
| G-r1 | multi local CB | 16 | 16 | 0 | 28 | 1.75 | 12 | 1 | 16 | 0 | 16 | 0 |
| G-r2 | multi local CB | 16 | 16 | 0 | 28 | 1.75 | 12 | 1 | 16 | 0 | 16 | 0 |
| G-r3 | multi local CB | 16 | 16 | 0 | 28 | 1.75 | 12 | 1 | 16 | 0 | 16 | 0 |
| H-r1 | coordinated | 16 | 16 | 0 | 28 | 1.75 | 12 | 1 | 16 | 0 | 16 | 0 |
| H-r2 | coordinated | 16 | 16 | 0 | 28 | 1.75 | 12 | 1 | 16 | 0 | 16 | 0 |
| H-r3 | coordinated | 16 | 16 | 0 | 28 | 1.75 | 12 | 1 | 16 | 0 | 16 | 0 |

Configured phases (A–D/G/H): outage 0.25s → recovering 0.4s → healthy drain 1.2s.  
Observed `recovery_duration_ms` ≈ 4.2–4.7s includes drain loops, not only wall phase sleeps.

---

## 4. A–D Strategy Comparison Audit

### Workload equivalence

| Parameter | A | B | C | D |
| --- | --- | --- | --- | --- |
| Offered logical ops | 12 | 12 | 12 | 12 |
| Workers (labels) | 1 | 1 | 1 | 1 |
| Phase timings | same | same | same | same |
| Downstream max concurrency | 4 | 4 | 4 | 4 |
| Recovering capacity | 2 | 2 | 2 | 2 |
| Per-op retry budget | **5** | **5** | **5** | **4** |
| Global retry budget | 10_000 | 10_000 | 10_000 | **20** |
| Strategy | immediate_retry | backoff | breaker | breaker_budget |

A–C share the same offered count, phases, and capacity. D differs by design (`per_op=4`,
`global_budget=20`) but **recorded outcomes are identical to C** in this matrix — the global
budget was not a differentiating factor under breaker short-circuiting.

### Reported values verification

| Claim | Verdict |
| --- | --- |
| A: 5.0× and 0/12 | **Confirmed** (60/12; classes EXHAUSTED:12; effects:0) |
| B: 4.92–5.0× and 2–5/12 | **Confirmed** (59–60 HTTP; completions 2,4,5) |
| C/D: 1.25× and 12/12 | **Confirmed** (15/12; COMPLETED:12; effects:12) |

### Retry-budget accounting

- Immediate retry (A) drives HTTP attempts during outage until `per_op_budget` exhausts → no
  residual attempts after recovery → 0 completions.
- Backoff (B) spreads attempts; some budget survives into recovering/healthy → partial
  completions. **This difference explains A vs B more than any breaker effect.**
- Breaker short-circuits use `consume_budget=False` (verified in `pipeline.py` /
  `retry_service.py`). Local rejections are **not** counted as downstream HTTP. C shows
  `breaker_rejections=12` with only 15 real HTTP attempts.

### Source vs downstream attempts

Amplification uses **downstream** `total_http_requests` (authoritative). Consumer
`retry_http_attempts` field counts drain-loop processings and must not be confused with
downstream HTTP.

### Completion predicate

Reconciliation marks `COMPLETED` when a `DownstreamOperation` exists for the operation id
(and processed/retry state agrees). Cell completions match `downstream_effects` counts.
No cell counted completion without a downstream effect row in reconciliation classes.

---

## 5. Circuit Breaker State-Machine Audit

| Property | Implementation |
| --- | --- |
| States | CLOSED / OPEN / HALF_OPEN |
| Opens on | Failure rate ≥ threshold over sliding window after `minimum_requests` |
| Counts as failure | HTTP 503, timeouts (configurable); **permanent excluded** |
| Matrix config | min_requests=3, threshold=0.5, open_seconds=0.25, half_open_max_probes=1, window=5s default |
| Probe success | Single success closes (intentional, aggressive) |
| Process restart | In-memory breaker; **resets** on process restart |
| OPEN durability | Schedules `retry_work` with `consume_budget=False`; does not ACK-and-forget in worker path |
| Budget | Short-circuits do not consume per-op HTTP budget |
| Outcome source | Records after real `call_create_operation` results (not simulated fake failures) |

Unit tests in `tests/test_experiment_007_breaker.py` exercise transitions. Matrix C evidence
shows transitions and local rejections alongside reduced HTTP.

**Race notes:** Schedule commit happens before return; Exp007 worker ACKs after
`process_payment_succeeded` returns (including scheduled). In-matrix path has no broker ACK.
Potential race: breaker OPEN deferral reschedules with delay tied to `breaker_open_seconds`
— can create retry churn, but budget is not consumed on those short-circuits.

**Multi-worker isolation:** Breakers are keyed by `owner` string in a process-local dict.
True multi-process isolation is **not** proven by matrix G/H.

---

## 6. Downstream Service Behavior

- Independent HTTP process started per cell (`start_downstream` / uvicorn).
- Own PostgreSQL (`experiments_downstream`).
- Idempotency: stable `operation_id` + fingerprint; conflict → 409 (tested).
- Commit-then-timeout mode exists; matrix A–H did not specialize on UNKNOWN cells (classes
  show EXHAUSTED/PARKED/COMPLETED, not UNKNOWN).
- Downstream metrics match consumer amplification denominators for HTTP totals in cells
  audited (e.g., A: 60 requests / 60×503).

Do not equate HTTP 201 alone with completion: reconciliation requires persisted
`DownstreamOperation` (and consumer processed/completed state).

---

## 7. HALF_OPEN Scenarios G and H

| Check | Finding |
| --- | --- |
| Four independent breaker instances | **Yes, in-process** (`w0`–`w3` keys) |
| Four OS process boundaries | **No** |
| Simultaneous downstream probes | **Not observed** (peak concurrency **1**) |
| Retry drain | Always `owners[0]` only |
| Downstream recovering capacity | 1 |
| G vs H outcomes | **Identical** (16/16, amp 1.75, HTTP 28, 503=12, br_rej=16) |
| Coordination leases | Flag differs (`coordinated=true` on H); no measured latency/access counters in artifacts |
| Why 1.75× / 16/16 both | Breaker limits HTTP; single drain owner completes backlog; no storm formed |

**Destructive recovery-storm hypothesis:** **INCONCLUSIVE** (not demonstrated).  
**Coordinated admission better/worse:** **INCONCLUSIVE** (treatments not differentiated).

Breaker snapshots show `w0` recovers to CLOSED with 1 successful probe; `w1`–`w3` often remain
OPEN with a single rejection and **zero** probe admissions — confirming uneven owner traffic,
not a four-way half-open burst.

---

## 8. DLQ and Replay (E / F)

### Mechanism distinction (precise)

| Mechanism | Used in matrix E/F? |
| --- | --- |
| RabbitMQ DLX / physical DLQ | **Not evidenced** for these cells |
| Durable `retry_work` PARKED / EXHAUSTED | **Yes** |
| Forced park via SQL state update | **Yes** (E/F explicitly set PARKED) |

Calling these cells “DLQ replay” in publication without the above distinction would overclaim.

### Blind replay (E)

- Downstream kept unavailable.
- Retries amplify HTTP (21 attempts / 6 ops = 3.5×).
- `blind_amplified_http: true`.
- Completions 0; classes EXHAUSTED:3 + PARKED:3.
- Duplicate effects 0 (idempotency / no commits).

### Controlled replay (F)

- Reject while unhealthy: status `rejected`, detail `downstream_not_ready` (recorded).
- After healthy: **3** distinct replay authorizations complete (`status: completed`).
- Reconciliation: COMPLETED:3, PARKED:3 — **three distinct logical operations** completed;
  **three remain unresolved/parked**.
- Original operation/event ids preserved via `ReplayAuthorization` + `retry_work`.
- Exclusive claim: controlled policy blocks second active auth (unit-tested).

Clearing parking / authorizing replay ≠ full recovery of the offered set (3/6).

---

## 9. Consumer Crash Boundaries

| Boundary | Code support | Matrix proof | Hard `os._exit`? |
| --- | --- | --- | --- |
| Before retry schedule | Implicit (no durable row → redelivery if broker path) | Not matrix-tested on Exp007 broker path | No in matrix |
| After schedule commit before ACK | Checkpoint `CONSUMER_AFTER_RETRY_SCHEDULE_COMMIT` + `maybe_lab_crash` | Not exercised in matrix | Available, unproven in matrix |
| During downstream HTTP | Client timeout → UNKNOWN path | Not specialized matrix cell | N/A |
| After downstream commit before response | Downstream `commit_then_timeout` + lookup | Unit/integration only | Simulated delay, not consumer crash |
| After response before local completion | Checkpoint `CONSUMER_AFTER_EFFECT_BEFORE_ACK` | Not matrix-exercised | Available, unproven in matrix |

Exp006 still covers hard-exit consumer crash before ACK on the **projection** path.
Exp007 pipeline crash safety is **partially instrumented, lightly proven**.

Acknowledged message without durable completion/schedule is a risk if ACK precedes durable
state; worker design ACKs after pipeline returns (schedule or complete). Matrix bypasses ACK.

---

## 10. Retry Scheduling and Ownership

- Unique `operation_id` on `retry_work`.
- Claims via `FOR UPDATE SKIP LOCKED` + lease expiry.
- Stale reclaim supported (tested).
- Breaker OPEN uses non-budgeted reschedule delay — can poll/reschedule without HTTP, but
  not a tight spin in the matrix (drain sleeps 30–40ms).
- Scheduler lag: **not recorded** as a first-class metric in artifacts.
- Fresh vs retry starvation: bulkheads exist; matrix did not stress competing fresh arrival
  during recovery with metrics for fairness.

---

## 11. Aggregate Gap Handling

- Supplemental table `aggregate_gap_blocks`; gated by `enforce_aggregate_order` (default
  **false**).
- Parks version ≥ 3 when enabled; unrelated aggregates not globally blocked by design.
- **Not exercised in matrix A–H.**
- No claim of ordered processing or authoritative rebuild is supported by matrix evidence.

---

## 12. Business Reconciliation

Independent classification sources: `retry_work`, `ProcessedEvent`, `DownstreamOperation`.

Matrix cells: `duplicate_business_effects = 0` everywhere. Formula
`max(0, effects - unique_offered_ids)` is coarse; uniqueness is primarily enforced by DB
unique constraint on `operation_id`. No INCONSISTENT classes appeared in recorded cells.

UNKNOWN: not present in matrix class histograms (A–H). Commit-then-timeout remains a
capability claim with unit-level evidence, not matrix demonstration.

---

## 13. Performance and Statistical Quality

- Sample size: **3 reps** per strategy — fine for directional comparison; **not** for p99.
- No p99 publication recommended from these cells.
- Generator “offered rate”: matrix offers a fixed batch, not a sustained rate schedule —
  **no generator lag metric**. Causal comparisons A vs B vs C are valid under shared phases
  and offered counts; D≈C is illustrative of non-binding budget, not a distinct treatment
  outcome. G vs H is **not** a causal differentiation.
- Peak concurrency never exceeded 1 in recorded cells — capacity limits were not the binding
  constraint during recovery for these runs.

---

## 14. Regressions and Quality Gates

| Gate | Result |
| --- | --- |
| Ruff (Exp007 scope) | Passed |
| Mypy (app/consumer/downstream/exp007) | Passed |
| Alembic heads | `006` |
| Pytest full suite run 1 | **143 passed** |
| Pytest full suite run 2 | **143 passed** |
| Exp006 rabbitmq-marked tests | Included in full suite (markers present; suite green) |
| Exp007 rabbitmq marker | **Absent** on Exp007 tests — broker integration for Exp007 is thin |

Experiments 001–006 remain covered by the green suite. Note: working tree includes a small
Exp006 scenario env pin (`CONSUMER_PIPELINE=projection_only`) to isolate Exp007 pipeline
leakage — preserve when reviewing diffs.

---

## 15. Publication Claims Classification

| # | Claim | Classification |
| --- | --- | --- |
| 1 | Immediate retries amplified HTTP without useful completion under tested config | **SUPPORTED** |
| 2 | Backoff preserved some retry budget into recovery | **SUPPORTED WITH QUALIFICATIONS** (same amp band; higher completions; budget/timing interaction) |
| 3 | Local CBs reduced real downstream HTTP attempts | **SUPPORTED** |
| 4 | Deferred work remained durably recoverable while OPEN | **SUPPORTED WITH QUALIFICATIONS** (durable `retry_work` yes; matrix path in-process) |
| 5 | Breaker strategies completed more logical ops under same workload | **SUPPORTED** (C/D 12/12 vs A 0/12 / B 2–5/12; A/B budget=5) |
| 6 | Multiple local breakers caused destructive HALF_OPEN storm | **INCONCLUSIVE** (not demonstrated; peak conc=1) |
| 7 | Coordinated recovery admission improved completion or load | **INCONCLUSIVE** (G≡H numerically) |
| 8 | Blind replay increased downstream calls without completing business ops | **SUPPORTED** (parking-based “replay”, not physical DLQ) |
| 9 | Controlled replay recovered ops safely after readiness | **SUPPORTED WITH QUALIFICATIONS** (3/6; 3 remain parked) |
| 10 | Stable business identities prevented duplicate downstream effects | **SUPPORTED** |
| 11 | RabbitMQ ACK timing + durable retry safe under demonstrated crash conditions | **SUPPORTED WITH QUALIFICATIONS** (Exp006 projection path; Exp007 barriers lightly proven) |
| 12 | Experiment proves production-grade resilience | **NOT SUPPORTED** |
| 13 | Experiment establishes universally optimal breaker/retry parameters | **NOT SUPPORTED** |

---

## 16. Evidence Gaps and Risks

1. Matrix does not exercise RabbitMQ + Exp007 worker for A–H evidence.
2. G/H lack multi-process workers and simultaneous probes.
3. E/F are parking/replay-controller tests, not broker DLQ proofs.
4. No UNKNOWN matrix cells; commit-then-timeout under-represented.
5. Aggregate-gap feature untested in matrix.
6. `recovery_duration_ms` conflates sleep + drain work; not first-success latency.
7. Duplicate-effect metric formula is weak (DB uniqueness carries the real invariant).
8. Dirty tree / uncommitted Exp007 — reproducibility requires freezing a commit later.
9. D treatment nearly identical to C in outcomes — do not overclaim budget synergy.
10. Coordination lease latency/access counts absent from artifacts.

---

## 17. Recommended Targeted Remediations (Audit Only — Not Implemented)

1. Re-run G/H with **N real consumer OS processes**, drain across all owners, and a
   recovering capacity low enough to force probe contention; record peak concurrency and
   probe admissions per owner.
2. Add at least one matrix cell through **RabbitMQ + `experiments.experiment_007.worker`**.
3. Rename or annotate E/F as **parked-work replay** unless physical DLQ round-trip is added.
4. Add UNKNOWN/commit-then-timeout matrix cell with reconciliation classes.
5. Record time-to-first-success and time-to-sustained-completion separately from phase sleeps.
6. Commit a clean SHA before external publication so artifacts pin to an immutable revision.

---

## 18. Reproduction Instructions

```bash
cd /Users/renandeocleciano/Projetos/engineering-beyond-assumptions
# Lab Postgres + RabbitMQ up; databases including experiments_downstream present
python -m downstream.bootstrap
python -m consumer.bootstrap
python -m experiments.experiment_007.runner --scenarios A,B,C,D,E,F,G,H --repetitions 3 --folder matrix
pytest -q
ruff check app consumer downstream experiments/experiment_007 tests/test_experiment_007_*.py
mypy app consumer downstream experiments/experiment_007
```

Raw evidence: `experiments/experiment_007/results/matrix/`.  
Protocol: `experiments/experiment_007/README.md`.  
ADR: `docs/adr/0008-recovery-policies-circuit-breakers-durable-replay.md`.  
Author technical report: `docs/experiment-007-technical-evidence-report.md`.

---

## Bottom Line

Recovery mechanisms **did** change business completion under measured conditions: immediate
retry made infrastructure busy and left work exhausted; local breakers made fewer downstream
calls and finished the offered set. That is a real correctness/availability trade-off, not
merely prettier HTTP charts.

They did **not** demonstrate a half-open storm, coordinated-admission benefit, physical DLQ
recovery, or production-grade crash resilience in the recorded matrix. Publish the first
story; do not publish the second.

**Engineering Beyond Assumptions.**  
*Real systems. Reproducible failures. Measured trade-offs.*
