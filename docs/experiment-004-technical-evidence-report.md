# Experiment 004 — Independent Performance and Reliability Evidence Report

**Document type:** Independent technical evidence report  
**Subject:** Experiment 004 — When Retries Become the Outage  
**Repository:** `engineering-beyond-assumptions`  
**Local path:** `/Users/renandeocleciano/Projetos/engineering-beyond-assumptions`  
**Report date:** 2026-11-28  
**Author role:** Independent Principal Backend / Performance / SRE Auditor  

> **Post-report remediation:** The connection-hold paradox, cold-start isolation,
> retry counters, and per-cell accounting were fixed after this audit. Corrected
> results live under `experiments/experiment_004/results/corrected/`. This report
> remains the audit of the **preliminary** `results/pilot/` evidence set and
> must not be mixed with corrected numbers. See
> `experiments/experiment_004/README.md`.

This report is for a Staff/Principal engineer without repository access. Claims are classified as **observed**, **source-code guarantee**, **test evidence**, **hypothesis**, **limitation**, or **Not verified / N/A**.

**No application code, tests, benchmarks, or historical experiment artifacts were modified while producing this report.** Read-only inspection and quality-gate commands were executed against the laboratory database URL.

---

## 1. Executive summary

Experiment 004 drives the real FastAPI `POST /transfers` path with an open-loop HTTP generator and compares retry policies with optional process-local admission under injected connection-held latency.

**Verified against JSON:** under offered **200** logical ops/s, **100 ms** `holding_connection` delay, **0.15 s** attempt timeout, and **1000** measured scheduled operations:

| Policy | Admission | Completed (3 reps) | Median completed | Attempts (median) | Attempt p99 (median) |
| --- | --- | --- | ---: | ---: | ---: |
| none | off | 973, 992, 999 | **992** | 1000 | **149.9 ms** |
| immediate | off | 762, 449, 0 | **449** | 1723 | **3279 ms** |
| full_jitter | off | 0, 0, 86 | **0** | 2115 | **4031 ms** |
| none | bounded 4 | 168, 160, 168 | **168** | 1000 | **120.5 ms** |
| deadline | bounded 4 | 186, 187, 195 | **187** | 4022 | **558 ms** |

Duplicate financial effects and reconciliation violations were **0** in every overload cell. Idempotency keys are reused across attempts (**source-code guarantee**).

**Publication readiness:** **READY WITH QUALIFICATIONS**.

Retry amplification and the admission latency/throughput trade-off are evidenced. Extreme full-jitter collapse is **reproducible in this harness** but **multi-causal** (timeouts while servers keep working, attempt inflation, generator schedule lag, residual process saturation). It must **not** be attributed to “jitter alone.” Several metrics are mislabeled or unavailable (see §12).

---

## 2. Repository and environment

### 2.1 Git state (**observed**)

| Field | Value |
| --- | --- |
| `HEAD` | `3da052c1466498c04e7cd90985f9952e3fbc4be4` (Experimental 3) |
| Working tree | **Dirty** — Experiment 004 uncommitted |
| JSON `git_commit_sha` | `3da052c…` with `working_tree_dirty: true` |

There is **no commit that uniquely pins** the Experiment 004 implementation. Reviewers must treat the dirty tree + JSON paths as the evidence set.

### 2.2 New / modified files (dirty tree)

**Modified:** `README.md`, `app/config.py`, `app/db.py`, `app/ledger/api.py`  

**New:** `app/ledger/admission.py`, `app/ledger/lab_latency.py`, `docs/adr/0005-overload-retries-admission.md`, `experiments/experiment_004/**`, `tests/test_experiment_004_*.py`

### 2.3 Versions (**observed** this audit host)

| Component | Value |
| --- | --- |
| Python | 3.13.11 |
| FastAPI | 0.165.0 |
| SQLAlchemy | 2.1.9 |
| httpx | 0.28.1 |
| uvicorn | 0.54.0 |
| PostgreSQL | 17.11 |
| Isolation | `read committed` |
| Host CPUs (`os.cpu_count`) | 10 |
| Docker CPU/memory limits | **Not re-measured** (N/A this session) |

### 2.4 Runtime configuration used in overload JSON

From `ovl-*-r200-*.json`:

| Setting | Value |
| --- | --- |
| Uvicorn workers | **1** (documented; separate processes on ports) |
| API ports | `:8002` (admission off), `:8003` (bounded) |
| Pool | `pool_size=5`, `max_overflow=5`, `pool_timeout=2.0` |
| Lab latency | `holding_connection`, **100 ms** |
| Offered RPS | 200 |
| Warmup / measure / recovery | 1 s / 5 s / 1–3 s |
| Attempt timeout | **0.15 s** |

Default code settings differ (`max_overflow=10`, `pool_timeout=30` in `app/config.py`); overload runs used env-overridden pool values recorded in JSON.

### 2.5 Process lifecycle and contamination (**observed**)

- Overload **admission-off** cells shared one long-lived uvicorn on **8002**.
- Admission cells used a **separate** process on **8003**.
- The laboratory DB was **not truncated between cells**; `transfers` / `idempotency_records` counts in JSON are **cumulative**.
- Immediate-retry completions **fell across reps** (762 → 449 → 0) on the same API process — strong evidence of **residual saturation / contamination**.
- At audit time, listeners still present: ssh `:8000`, Python `:8001`, `:8002`, `:8003` (leftover lab processes).

### 2.6 Architecture

```text
Generator (asyncio + httpx, open-loop schedule)
    -> HTTP POST /transfers + Idempotency-Key
API (uvicorn, 1 worker)
    -> admission permit (optional, lab)
    -> inject_before_db (optional)
    -> Session / pool checkout
    -> inject_holding_connection (100 ms sleep while connection held)
    -> execute_idempotent_transfer (Exp 003)
    -> commit
PostgreSQL 17
```

### 2.7 Reproduction commands (as documented)

```sh
# API (example overload / no admission)
export DATABASE_URL='postgresql+psycopg://experiments:experiments@localhost:5434/experiments'
export EXPERIMENT_004_LAB=true
export EXPERIMENT_004_ADMISSION=off
export EXPERIMENT_004_LATENCY_MODE=holding_connection
export EXPERIMENT_004_LATENCY_MS=100
export DB_POOL_SIZE=5 DB_MAX_OVERFLOW=5 DB_POOL_TIMEOUT=2
uvicorn app.main:app --host 127.0.0.1 --port 8002

# Generator cell
python -m experiments.experiment_004.benchmark \
  --base-url http://127.0.0.1:8002 \
  --scenario overload-matrix --workload independent \
  --offered-rps 200 --warmup-s 1 --duration-s 5 --recovery-s 3 \
  --attempt-timeout-s 0.15 --retry-policy none \
  --admission-strategy off --repetition 1 \
  --output experiments/experiment_004/results/pilot/ovl-none-off-r200-r1.json
```

---

## 3. Load generator audit

### 3.1 Open-loop design (**source-code guarantee**)

`experiments/experiment_004/generator.py` schedules arrivals on a fixed interval (`1/offered_rps`), `create_task`s work without awaiting completion, then `gather`s. Arrivals are independent of response completion.

Semaphore `max_in_flight_logical=10_000` is far above 1000 scheduled ops — **not** a closed-loop bottleneck for these cells.

### 3.2 Idempotency key reuse (**source-code guarantee**)

One key per logical operation: `key = unique_idempotency_key(...)` outside the attempt loop; all retries send the same header.

### 3.3 Did the generator sustain 200 offered ops/s?

| Config | Missed arrivals (3 reps) | Schedule lag p99 / max |
| --- | --- | --- |
| none / off | 0, 0, 0 | ≤1 ms / ≤5 ms |
| none / bounded | 0, 9, 0 | ≤4 ms / ≤13 ms |
| immediate / off | 777, 1337, 1399 | up to **3.2 s** max lag |
| full_jitter / off | 1748, 2065, 2085 | up to **6.6 s** max lag |
| deadline / bounded | 3223, 3378, 3590 | up to **1.5 s** max lag |

**Observed:** For `none`, the schedule was sustained (missed≈0). Under retry storms, the event loop **did not** sustain on-time dispatch; “offered 200/s” remains the *intent*, while actual dispatch lagged heavily. Wall clocks for those cells were ~14–15 s versus 5 s measure + 1 s warmup.

### 3.4 Client connection limits

httpx `AsyncClient` used default limits (typically max 100 connections). **Not explicitly configured** in the generator. Under thousands of concurrent tasks, client pool queueing is a **plausible contributor** to multi-second attempt timings (**hypothesis**, not isolated).

### 3.5 Outstanding work after load stops

`recovery_s` sleep + drain polling of lab `/lab/experiment-004/metrics` inflight. For retry-collapse cells, `quiescent=false` and `pool_after=null` (metrics fetch failed) — drain **did not prove** quiescence.

---

## 4. Timeout and retry semantics

### 4.1 Policies (`retries.py`)

| Name | max_attempts | Backoff | Logical deadline |
| --- | ---: | --- | --- |
| none | 1 | none | none |
| immediate | 4 | 0 delay | 2000 ms |
| exponential | 4 | exp capped | 3000 ms |
| full_jitter | 4 | U(0, exp) seedable | 3000 ms |
| deadline | 6 | full jitter | **1500 ms** |

### 4.2 Retry eligibility

Retryable: timeouts, 429/503, selected 5xx/408/502/504.  
Non-retryable: 400/404/409/422.

### 4.3 Timeouts vs multi-second p99

Configured per-attempt timeout is **0.15 s**. Yet many timeout attempts record latencies of **hundreds of ms to multi-second** (e.g. immediate r3 attempt p50 **2679 ms**, full_jitter p99 **~4 s**).

**Interpretation (evidence-backed, not fully isolated):**

1. Attempt timer wraps `await client.post(...)` until exception handling completes.
2. Under extreme asyncio task pileup (schedule lag seconds), timeout delivery and bookkeeping are delayed — **measurement inflation / event-loop saturation artifact**.
3. Therefore multi-second “attempt p99” under collapse is **partly a client-runtime artifact**, not proof that HTTP read waited multi-second under a working 150 ms timeout alone.

Logical-operation p99 includes retries + backoff + scheduling delay (e.g. full_jitter logical p99 **~6.5–6.8 s**).

### 4.4 Client cancel vs server work

Client timeout aborts the HTTP wait only. Server `holding_connection` sleep + transfer can continue. Cumulative DB `transfers` kept rising while client completions hit 0 (**observed**).

### 4.5 Metric naming defect

For `none` + bounded, JSON shows `retry_exhausted ≈ 832` with `max_attempts=1`. Code increments `retry_exhausted` whenever the **last** attempt fails — including first-and-only attempts. This is **mislabeled**; it is “terminal unsuccessful attempts,” not “retries exhausted after retrying.”

---

## 5. Key results — per-run overload table

Common: scheduled=1000, offered_rps=200, dups=0, violations=0 unless noted.  
**Pool wait p95/p99:** N/A (not instrumented).  
**Pending at drain:** N/A as count; `quiescent` boolean only.  
**Server-committed transfers (per cell):** N/A — JSON `transfers` is **cumulative DB total**, not cell-delta.

### 5.1 none / admission off (`:8002`)

| File | Rep | Completed | Unknown | Attempts | Timeouts | Att p50/p99 | Log p99 | Lag max | Missed | Quiescent |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | --- |
| `.../ovl-none-off-r200-r1.json` | 1 | 973 | 27 | 1000 | 27 | 112.8 / 151.7 | 151.7 | 4.8 | 0 | true |
| `.../ovl-none-off-r200-r2.json` | 2 | 992 | 8 | 1000 | 8 | 112.4 / 149.9 | 149.9 | 3.0 | 0 | true |
| `.../ovl-none-off-r200-r3.json` | 3 | 999 | 1 | 1000 | 1 | 112.4 / 143.7 | 143.7 | 2.8 | 0 | true |

Peak pool checked_out: **10**. Completed unique ops/s ≈ **194–200**.

### 5.2 immediate / off

| File | Rep | Completed | Unknown | Attempts | Timeouts | Att p99 | Log p99 | Lag max | Missed | Quiescent |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `ovl-immediate-off-r200-r1.json` | 1 | 762 | 238 | 1723 | 961 | 374 | 1113 | 951 | 777 | false |
| `ovl-immediate-off-r200-r2.json` | 2 | 449 | 551 | 1982 | 1533 | 3279 | 3803 | 2829 | 1337 | false |
| `ovl-immediate-off-r200-r3.json` | 3 | 0 | 1000 | 1482 | 1482 | 5813 | 6529 | 3237 | 1399 | false |

Attempts/s reported 296–396 (> offered) — **retry amplification**. Completions unstable across reps.

### 5.3 full_jitter / off

| File | Rep | Completed | Unknown | Failed | Attempts | Timeouts | Att p99 | Lag max | Quiescent |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| r1 | 1 | 0 | 818 | 182 | 1842 | 1842 | 4173 | 5740 | false |
| r2 | 2 | 0 | 754 | 246 | 2115 | 2115 | 3899 | 6558 | false |
| r3 | 3 | 86 | 653 | 261 | 2375 | 2289 | 4031 | 4584 | false |

Status counts empty (all timeouts). Median completed **0**.

### 5.4 none / bounded 4 (`:8003`)

| File | Rep | Completed | Failed | Attempts | 503 | Att p99 | Lag max | Peak inflight | Rejected |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| r1 | 1 | 168 | 832 | 1000 | 832 | 120.5 | 2.2 | 4 | 996 |
| r2 | 2 | 160 | 836 | 1000 | 836 | 123.5 | 13.4 | 4 | 1000 |
| r3 | 3 | 168 | 832 | 1000 | 832 | 120.1 | 2.8 | 4 | 996 |

Schedule sustained. Peak pool checked_out **4** (matches admission). Quiescent **true**.

### 5.5 deadline / bounded 4

| File | Rep | Completed | Failed | Attempts | 503 | Att p99 | Log p99 | Lag max | Rejected |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| r1 | 1 | 186 | 814 | 3823 | 3630 | 824 | 2137 | 1547 | 4432 |
| r2 | 2 | 187 | 813 | 4022 | 3829 | 558 | 1882 | 1518 | 4633 |
| r3 | 3 | 195 | 805 | 4587 | 4392 | 120 | 1502 | 1259 | 5200 |

Slightly higher completions than bounded/none; **massive** 503-driven retry traffic; schedule lag severe.

---

## 6. Why did full jitter nearly stop completions?

### 6.1 Evidence-backed timeline

1. Load: 200 new logical ops/s into an API that holds a DB connection **100 ms** before transfer work; client gives up at **150 ms**.
2. With `none`, most calls finish ~112 ms (p50) — just inside the timeout; ~1–27 timeouts/rep.
3. With retries, each timeout immediately (or after jitter ≤400 ms) spawns more concurrent attempts while prior server work may still be finishing.
4. Concurrent demand exceeds comfortable pool/thread capacity; queueing grows; more attempts miss the 150 ms client budget → more timeouts → more retries (**amplification loop**).
5. Generator schedule lag rises to **seconds**; missed arrivals explode; event loop overload inflates recorded attempt latencies beyond the nominal timeout.
6. Client marks operations `unknown` after retry budget/deadline while the server can still commit (DB transfer totals keep increasing).
7. Later repetitions on the **same** uvicorn process start already degraded (immediate collapse progression).

### 6.2 Causal factors

| Factor | Role |
| --- | --- |
| Real backend saturation / queueing | **Likely** — timeouts rise only when load+retries escalate |
| Pool exhaustion | **Partial** — peak checked_out hit 10 (pool max) on healthy none/off; collapse cells often lack pool snapshots |
| PostgreSQL lock contention | **Not evidenced** — lock_wait_sessions snapshots stayed 0 |
| Server work after client timeout | **Confirmed** — commits continue; hold is before locks but still occupies pool |
| Generator overload / unbounded tasks | **Confirmed** — lag max multi-second; 10k inflight cap unused but thousands of tasks |
| Deadline handling | Applies to full_jitter (3 s) / deadline (1.5 s); extends logical duration |
| Retry eligibility bugs | **Not found** for this failure mode |
| Backoff “bug” | Full jitter ≤400 ms cannot alone explain multi-second attempt samples |
| Stale processes / contamination | **Confirmed contributor** to cross-rep instability |
| Completion accounting | Client `completed` is HTTP success only; not equal to server commits |
| “Jitter itself” | **Not isolated** — no A/B of immediate vs jitter under identical recovered cold starts |

### 6.3 Verdict

**INCONCLUSIVE** as a claim that full jitter uniquely caused failure.  
**CONFIRMED** that **retrying timeouts under this overload configuration** produced fewer client completions, more attempts, worse tails, and generator collapse relative to `none`.

---

## 7. Admission control audit

### 7.1 Implementation (**source**)

```41:54:app/ledger/api.py
def get_transfer_session() -> Iterator[Session]:
    with transfer_admission.permit() as admitted:
        if not admitted:
            ... HTTPException ...
        inject_before_db()
        with SessionLocal() as session:
            inject_holding_connection()
            yield session
```

- Admission **before** pool checkout: **yes**.
- `bounded`: non-blocking semaphore → **503** + `Retry-After: 1`.
- `bounded_wait`: timed wait → **429** (not used in saved overload cells).
- Permit release in `finally`: **yes**.
- Scope: **one process**; not multi-worker global.

### 7.2 Outcomes vs no admission

| Dimension | none/off | none/bounded |
| --- | --- | --- |
| Client completions | ~992/1000 | ~168/1000 |
| Attempt p99 | ~150 ms | ~121 ms |
| Attempts | 1000 | 1000 |
| Stability across reps | High | High |
| Peak pool | 10 | 4 |
| Useful throughput | ~195–200 completed/s | ~32–34 completed/s |

**Observed:** admission improved **tail stability** and capped concurrency; it **reduced** successful completions. That is a trade-off, not a pure reliability win.

Deadline+bounded raised completions slightly (~187) but multiplied attempts via 503 retries — often **worse** for shared resources if many clients behave that way.

---

## 8. Database pool and wait attribution

| Stage | Status |
| --- | --- |
| Generator scheduling delay | **Observed** (`schedule_lag_ms`) |
| Admission wait | **Not timed**; rejects counted |
| Pool checkout wait | **N/A** (no wait histogram) |
| Connection-held injected time | **Configured** 100 ms after checkout, **before** transfer/locks |
| DB lock wait | Snapshots only; 0 in sampled JSON |
| SQL execution time | **N/A** |
| HTTP response time | Combined into attempt latency |

**Hold placement:** connection acquired → sleep 100 ms → handler runs transfer (locks later). This stresses the **pool**, not row locks, during the sleep.

Pool sizing 5+5=10 aligns with peak_checked_out=10 without admission. Admission 4 caps peak_checked_out at 4.

---

## 9. Financial and idempotency correctness

| Check | Result |
| --- | --- |
| Same key on retries | **Source guarantee** |
| `duplicate_transfer_effects` | **0** all overload cells |
| `violations` | **0** all overload cells |
| transfers == idempotency_records (cumulative) | **Observed** in sampled files |
| Client completed vs server committed | **Divergent under timeouts** — client unknown/fail while DB may commit |
| Drain before reconcile | Attempted; **failed to confirm quiescent** on collapse cells |

Idempotency prevented double application of the same key. It does **not** make client-visible success equal server commit under timeout.

---

## 10. Statistical quality

- Overload configs: **3 repetitions** each (except where noted).
- `none/off` and `none/bounded`: low variance.
- `immediate/off`: **extreme variance** (0–762 completions) — rankings by median are fragile.
- `full_jitter/off`: consistently near-zero completions (0, 0, 86).
- Sample sizes for p99: attempt n ≈ 1000–4500 (adequate count); but collapse p99s are **contaminated by loop delay**.
- Workloads are comparable in offered schedule parameters; **effective** load differs once retries/lag explode — comparisons must state that.

Extreme retry-collapse results are **directionally reproducible** in this harness, not tightly reproducible as a single completion number.

---

## 11. Quality gates (this audit)

| Check | Result |
| --- | --- |
| Ruff | Pass |
| Mypy | Pass (50 files) |
| Alembic | `003 (head)` |
| Pytest #1 | **52 passed** |
| Pytest #2 | **52 passed** |
| Postgres collected | **40**/52 selected |

Lab env vars were unset for the suite run to avoid cross-test contamination.

---

## 12. Publication claims

| # | Claim | Verdict | Confidence | Qualification |
| --- | --- | --- | --- | --- |
| 1 | Immediate retries amplified request load under overload | **Supported** | High | Attempts 1.5k–2.0k vs 1.0k; cross-rep instability |
| 2 | Full jitter increased attempts without improving completions here | **Supported as config result** | High | Do **not** say jitter uniquely caused failure |
| 3 | Admission reduced measured tail latency | **Supported** vs retry collapse; mild vs none/off | Medium-High | ~121 vs ~150 ms p99; mainly rejects work |
| 4 | Admission reduced successful operations | **Supported** | High | ~168 vs ~992 |
| 5 | Client timeout ≠ stop server execution | **Supported** | High | Continues hold+commit; growing DB counts |
| 6 | Idempotency prevented duplicate financial effects | **Supported** | High | dups=0, records match transfers cumulatively |
| 7 | Connection pool pressure contributed | **Plausible / partial** | Medium | Peak 10 without admission; wait times N/A |
| 8 | Multi-second p99 is pure tail latency amplification | **Qualified** | Medium | Mix of real queueing + **client loop measurement artifact** |
| 9 | System recovered after overload | **Partial** | Medium | bounded drained cleanly; retry storms often `quiescent=false` |
| 10 | Generalize beyond this config | **Not supported** | — | Single host, 1 worker, injected hold, dirty tree, pilot scale |

---

## 13. Final assessment

### Confirmed findings

1. Open-loop HTTP load against real transfers with Exp 003 idempotency.
2. Without retries, 200/s offered load mostly completed with ~150 ms attempt p99 under 100 ms hold.
3. Immediate/full-jitter retries increased attempts and reduced client completions; variance includes total collapse.
4. Bounded admission (4) kept attempt p99 ~120 ms and peak pool 4, with ~83% 503 rejections.
5. Zero duplicate financial effects and zero reconciliation violations in recorded overload cells.
6. Quality suite green twice at 52 tests.

### Unexpected results

- Attempt latencies far above the 150 ms timeout under collapse (event-loop / client artifact).
- `retry_exhausted` counted on non-retry policies.
- Cumulative DB counters make per-cell server commit totals unavailable.
- Leftover uvicorn processes and progressive degradation across reps.

### Measurement defects

1. No per-cell transfer delta / server-commit confirmation tied to client outcomes.  
2. Pool checkout wait percentiles absent.  
3. Collapse cells lack pool/admission end snapshots (`null`).  
4. `retry_exhausted` mislabeling.  
5. httpx connection limits not pinned/documented in results.  
6. Shared dirty API process between adversarial cells.

### Remaining risks

- Publishing “jitter caused the outage” without cold-start isolation.  
- Readers equating client timeout with rollback.  
- Treating admission as universally better reliability rather than a throughput trade-off.  
- Uncommitted code tree.

### Required corrections (do not implement in this audit)

1. Truncate or namespace DB per cell; record commit deltas.  
2. Restart or health-gate API between adversarial strategies.  
3. Fix `retry_exhausted` semantics; split attempt latency into queue vs network.  
4. Instrument pool wait and explicit client limit settings.  
5. Cold-start A/B: immediate vs full_jitter vs none.  
6. Commit Experiment 004 for a reproducible SHA.

### Reproducibility assessment

Directional effects (retry amplification; admission latency/throughput trade-off; idempotency) are reproducible in this lab. Exact completion counts under retry storms are **not** stable across repetitions on a warm process.

### Publication readiness

## READY WITH QUALIFICATIONS

**Justification:** The evidence supports an article that retries under overload can amplify load and harm client success, that admission can stabilize latency by rejecting work, and that idempotency still prevents duplicate money movement. Qualifications are mandatory: pilot scale, injected latency, single worker, dirty tree, contaminated multi-second p99 under collapse, and incomplete server-commit-vs-client-success accounting. The title *When Retries Become the Outage* is **directionally justified**; claims must stay tied to this configuration and must not over-assign blame to jitter or claim production-general capacity results.

**Do not declare these mechanisms certified for production traffic engineering.**

---

*End of independent technical evidence report — Experiment 004.*
