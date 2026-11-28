# Experiment 004 — Final Publication Evidence Review

**Document type:** Independent Staff/Principal performance evidence review  
**Subject:** Corrected Experiment 004 — When Retries Become the Outage  
**Evidence set:** `experiments/experiment_004/results/corrected/`  
**Review date:** 2026-11-28  
**Scope:** Read-only review of corrected implementation and stored JSON. No code changes; no benchmark re-runs.

Claims below are tagged **observed**, **source-code guarantee**, **test evidence**, **hypothesis**, or **limitation**.

Preliminary `results/pilot/` numbers are **out of scope** for publication claims except as labeled historical defects.

---

## Executive verdict

**READY WITH QUALIFICATIONS.**

The corrected matrix is scientifically usable for a carefully worded article: true connection hold, cold-start isolation, per-cell commit accounting, and zero financial duplicates/violations across all 45 cells. Safe claims center on (1) overload collapse without admission under a real connection-held delay, (2) admission as a latency/stability vs throughput trade-off, and (3) idempotent retries not creating duplicate money movement. Unsafe claims include universal policy rankings, production capacity numbers, and treating multi-second p99 under retry storms as pure backend latency.

---

## 1. Corrected `holding_connection` checkout and release

### Source path (**source-code guarantee**)

```45:64:app/ledger/api.py
def get_transfer_session() -> Iterator[Session]:
    ...
        with SessionLocal() as session:
            inject_session_created_before_checkout()
            inject_holding_connection(session)
            yield session
```

```42:54:app/ledger/lab_latency.py
def inject_holding_connection(session: Session) -> None:
    ...
    session.connection()
    time.sleep(delay_ms / 1000.0)
```

1. Admission permit (optional) is acquired first.  
2. A SQLAlchemy `Session` is opened.  
3. `session.connection()` forces a **physical DBAPI checkout** from the pool.  
4. The injected sleep runs while that connection remains checked out.  
5. The request handler then uses the same session/transaction for the transfer.  
6. On dependency teardown, `SessionLocal` context exit returns the connection to the pool (check-in). A post-commit `refresh` may briefly check out again (**observed** in hold-duration samples: one long hold ≈ inject+work, one short post-commit hold).

Legacy mode `session_created_before_checkout` deliberately sleeps **without** checkout and must not be described as connection-held latency.

### Measurement corroboration (**observed** / **test evidence**)

- Unit/integration tests in `tests/test_experiment_004_connection_hold.py` assert checkout before sleep and hold duration ≥ configured delay.  
- Corrected matrix cells with admission off and successful completions show hold-duration p99 ≈ 112–116 ms under 100 ms inject (service time + overhead).  
- Near-capacity cells reach `peak_checked_out = 10` (= `pool_size + max_overflow`), matching a true pool ceiling.  
- Theoretical hold capacity recorded in every cell: **100 ops/s** (`10 / 0.1`).

**Release caveat (**limitation**):** checkout/check-in is pool-lifecycle based. Client HTTP timeout does **not** cancel server-side hold or commit work. Overload cells that required `SIGKILL` left `checked_out = 10` at drain cutoff (**observed**).

---

## 2. Corrected matrix — all repetitions

**Common configuration (**observed** in every cell JSON):**

| Parameter | Value |
| --- | --- |
| Evidence generation | `corrected`, metric semantics v2 |
| Latency mode | `holding_connection`, 100 ms |
| Pool | size 5, overflow 5, timeout 2.0 s |
| Theoretical hold capacity | 100 ops/s |
| Attempt timeout | 0.25 s |
| Measure window | 5.0 s (+ 1.0 s warmup excluded from measured keys) |
| Workload | independent pairs |
| HTTP 429 | **0** in all cells (`bounded` returns **503**) |
| Duplicate financial effects | **0** |
| Invariant violations | **0** |
| Distinct API PIDs | **45 / 45** |

Offered rates: below **40**/s → 200 scheduled; near **85**/s → 425; over **200**/s → 1000.

### 2.1 Below capacity (~40 offered ops/s)

| Cell | Rep | Disp | Done | Server | Unk | Fail | Att | Retry att | TO | 503 | Att p50/p95/p99 | Log p99 | Wait p99 | Peak pool | Lag max | Q | Rec s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | --- | ---: |
| A none/off | 1 | 200 | 200 | 200 | 0 | 0 | 200 | 0 | 0 | 0 | 112.2/115.3/116.0 | 116.0 | 0.008 | 5 | 1.2 | Y | 0.06 |
| A none/off | 2 | 200 | 200 | 200 | 0 | 0 | 200 | 0 | 0 | 0 | 114.8/115.3/115.5 | 115.5 | 0.005 | 5 | 1.2 | Y | 0.06 |
| A none/off | 3 | 200 | 200 | 200 | 0 | 0 | 200 | 0 | 0 | 0 | 114.4/115.4/115.6 | 115.6 | 0.008 | 5 | 1.3 | Y | 0.06 |
| B immediate/off | 1 | 200 | 200 | 200 | 0 | 0 | 200 | 0 | 0 | 0 | —/—/115.4 | 115.4 | 0.009 | 5 | 1.3 | Y | 0.06 |
| B immediate/off | 2 | 200 | 200 | 200 | 0 | 0 | 200 | 0 | 0 | 0 | —/—/115.5 | 115.5 | 4.4 | 5 | 1.2 | Y | 0.06 |
| B immediate/off | 3 | 200 | 200 | 200 | 0 | 0 | 200 | 0 | 0 | 0 | —/—/115.6 | 115.6 | 0.005 | 5 | 1.3 | Y | 0.06 |
| C jitter/off | 1 | 200 | 200 | 200 | 0 | 0 | 200 | 0 | 0 | 0 | —/—/115.4 | 115.4 | 0.005 | 5 | 1.2 | Y | 0.06 |
| C jitter/off | 2 | 200 | 200 | 200 | 0 | 0 | 200 | 0 | 0 | 0 | —/—/115.6 | 115.6 | 0.006 | 5 | 1.3 | Y | 0.06 |
| C jitter/off | 3 | 200 | 200 | 200 | 0 | 0 | 200 | 0 | 0 | 0 | —/—/123.5 | 123.5 | 5.1 | 6 | 2.1 | Y | 0.06 |
| D none/bounded4 | 1 | 200 | 160 | 160 | 0 | 40 | 200 | 0 | 0 | 40 | 114.0/115.9/117.4 | 117.4 | 0.007 | 4 | 1.3 | Y | 0.06 |
| D none/bounded4 | 2 | 200 | 160 | 160 | 0 | 40 | 200 | 0 | 0 | 40 | 114.4/116.0/118.0 | 118.0 | 0.023 | 4 | 1.2 | Y | 0.06 |
| D none/bounded4 | 3 | 200 | 159 | 159 | 0 | 41 | 200 | 0 | 0 | 41 | 112.3/116.1/116.5 | 116.6 | 0.008 | 4 | 1.3 | Y | 0.06 |
| E jitter/bounded4 | 1 | 200 | 169 | 169 | 0 | 31 | 311 | 111 | 0 | 142 | —/—/117.6 | **1320** | 0.009 | 4 | **1209** | Y | 0.06 |
| E jitter/bounded4 | 2 | 200 | 169 | 169 | 0 | 31 | 311 | 111 | 0 | 142 | —/—/119.3 | **1319** | 0.025 | 4 | **1208** | Y | 0.06 |
| E jitter/bounded4 | 3 | 200 | 170 | 170 | 0 | 30 | 309 | 109 | 0 | 139 | —/—/118.3 | **1322** | 0.006 | 4 | **1208** | Y | 0.06 |

(Where “—” appears in att p50/p95 for brevity in B/C/E, HTTP-wall and attempt percentiles match within ~0.01 ms in stored JSON; full values are in the cell files.)

### 2.2 Near capacity (~85 offered ops/s)

| Cell | Rep | Disp | Done | Server | Fail | Att | Retry att | 503 | HTTP p99 | Log p99 | Wait p99 | Peak | Lag max | Q |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| A none/off | 1–3 | 425 | **425** | 425 | 0 | 425 | 0 | 0 | 115–117 | 115–117 | 2–5 | **10** | ≤2.0 | Y |
| B immediate/off | 1–3 | 425 | **425** | 425 | 0 | 425 | 0 | 0 | 115–**196** | 115–196 | 3–**47** | 10 | ≤4.0 | Y |
| C jitter/off | 1–3 | 425 | **425** | 425 | 0 | 425 | 0 | 0 | 117–136 | 117–136 | 2–9 | 10 | ≤2.0 | Y |
| D none/bounded4 | 1–3 | 425 | **164–170** | =done | 255–261 | 425 | 0 | 255–261 | 118–121 | 118–121 | ≤0.02 | **4** | ≤5.8 | Y |
| E jitter/bounded4 | 1–3 | 425 | **192–200** | =done | 225–233 | **1321–1353** | 896–928 | 1121–1161 | 121–123 | **~1325** | ≤0.01 | 4 | **~1210** | Y |

Unknowns and timeouts: **0** for all near cells. Duplicates/violations: **0**.

### 2.3 Overload (~200 offered ops/s)

| Cell | Rep | Disp | Done | Server | Unk | Fail | Att | Retry att | TO | 503 | HTTP p99 | Log p99 | Wait p99 | Peak | Lag max | Q | Forced kill |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| A none/off | 1 | 1000 | 0 | **0** | 1000 | 0 | 1000 | 0 | 1000 | 0 | 256 | 256 | **2006** | 10 | 27 | N | Y |
| A none/off | 2 | 1000 | 0 | **0** | 1000 | 0 | 1000 | 0 | 1000 | 0 | 255 | 255 | **2007** | 10 | 4 | N | Y |
| A none/off | 3 | 1000 | 0 | **0** | 1000 | 0 | 1000 | 0 | 1000 | 0 | 255 | 255 | **2015** | 10 | 5 | N | Y |
| B immediate/off | 1–3 | 1000 | 0 | **0** | 1000 | 0 | 1100–1114 | 100–114 | =att | 0 | **4025–4203** | **5359–5870** | N/A* | N/A* | **2918–3766** | N | N |
| C jitter/off | 1–3 | 1000 | 0 | **0** | 1000 | 0 | 1114–1361 | 114–361 | =att | 0 | **3929–4025** | **5987–6422** | N/A* | N/A* | **2914–6047** | N | N |
| D none/bounded4 | 1 | 1000 | 165 | 165 | 0 | 835 | 1000 | 0 | 0 | 835 | 120.5 | 120.5 | 0.008 | 4 | 40 | Y | N |
| D none/bounded4 | 2 | 1000 | 167 | 167 | 0 | 833 | 1000 | 0 | 0 | 833 | 119.2 | 119.2 | 0.013 | 4 | 1.1 | Y | N |
| D none/bounded4 | 3 | 1000 | 164 | 164 | 0 | 836 | 1000 | 0 | 0 | 836 | 120.9 | 120.9 | 0.005 | 4 | 1.1 | Y | N |
| E jitter/bounded4 | 1 | 1000 | 192 | 192 | 0 | 808 | 3719 | 2719 | 0 | 3527 | 117.7 | **1323** | 0.003 | 4 | **1225** | Y | N |
| E jitter/bounded4 | 2 | 1000 | 194 | 194 | 0 | 806 | 3713 | 2713 | 0 | 3519 | 118.7 | **1326** | 0.006 | 4 | **1370** | Y | N |
| E jitter/bounded4 | 3 | 1000 | 190 | 190 | 0 | 810 | 3709 | 2709 | 0 | 3519 | 120.2 | **1325** | 0.012 | 4 | **1208** | Y | N |

\*Pool end snapshots were `null` when lab metrics could not be fetched after collapse (`pool_metrics_after` missing). Do not invent wait/peak values for those cells.

### 2.4 Median summary (publication-oriented)

| Cell | Offered/s | Done med | Server med | Att med | HTTP p99 med | Quiescent |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| below-A | 40 | 200 | 200 | 200 | 116 | 3/3 |
| below-B | 40 | 200 | 200 | 200 | 116 | 3/3 |
| below-C | 40 | 200 | 200 | 200 | 116 | 3/3 |
| below-D | 40 | 160 | 160 | 200 | 117 | 3/3 |
| below-E | 40 | 169 | 169 | 311 | 118 | 3/3 |
| near-A | 85 | 425 | 425 | 425 | 116 | 3/3 |
| near-B | 85 | 425 | 425 | 425 | 125 | 3/3 |
| near-C | 85 | 425 | 425 | 425 | 118 | 3/3 |
| near-D | 85 | 168 | 168 | 425 | 120 | 3/3 |
| near-E | 85 | 195 | 195 | 1330 | 121 | 3/3 |
| over-A | 200 | 0 | 0 | 1000 | 255 | 0/3 |
| over-B | 200 | 0 | 0 | 1107 | 4179 | 0/3 |
| over-C | 200 | 0 | 0 | 1122 | 3961 | 0/3 |
| over-D | 200 | **165** | **165** | 1000 | **121** | 3/3 |
| over-E | 200 | **192** | **192** | **3713** | **119** | 3/3 |

---

## 3. Why bounded admission reduces completions “below capacity”

**Observed:** at 40 offered ops/s, strategies A/B/C complete **200/200**. Strategy D (bounded max inflight **4**) completes only **~160/200** with **~40× 503**.

This is not a paradox once capacities are separated:

| Resource | Limit | Theoretical service rate at 100 ms hold |
| --- | ---: | ---: |
| DB pool | 10 connections | **100 ops/s** |
| Admission (`max_inflight=4`) | 4 concurrent admits | **40 ops/s** |

The “below” band is below **pool** capacity (~40% of 100/s) but sits **at** the admission concurrency ceiling (4 / 0.1 s = 40/s). With open-loop arrivals and ~100 ms hold, the semaphore rejects excess work even though the pool still has headroom (peak pool under D = **4**, not 10).

**Strongest evidence against** “admission hurts an underloaded system”: the system is underloaded relative to the pool, not relative to the configured admission limit. Against “admission always improves reliability here”: it reduces successful business operations by design whenever offered load exceeds `max_inflight / hold_time`.

---

## 4. Overload at 200 ops/s with admission off (Strategy A)

**Observed (3/3 reps):**

- Client-confirmed completions: **0**  
- Server-committed transfers for measured keys: **0**  
- Client-unknown outcomes: **1000** (all attempt timeouts)  
- Peak pool: **10**; pool timeouts / acquisition failures: **~277–280**  
- Checkout wait p50/p99: **~2002 / ~2006–2015 ms** (= `pool_timeout`)  
- HTTP/attempt p99: **~255 ms** ≈ configured **0.25 s** timeout + few ms overshoot  
- Schedule lag: low (max mostly &lt; 5 ms; one rep 27 ms) — generator kept the offer rate  
- Quiescence: **false**; remaining `pool_checked_out=10`; process **force-killed** (`SIGKILL`)

**Interpretation:** offered load is 2× theoretical hold capacity. New requests pile up on pool acquisition. Clients abandon at 250 ms while servers still wait up to ~2 s for a connection. Measured-key accounting found **no commits**. That is stronger than “unknown whether commit happened”: for this run prefix, **zero** completed idempotency records with transfer IDs were present after drain/kill.

**Ambiguity that remains (**limitation**):** client timeout ≠ rollback. In-flight holds killed by `SIGKILL` never became measured commits; we must not claim the database “rolled back 1000 transfers.” We **can** claim: no measured logical operation both completed on the client and committed on the server, and no measured commit was recorded for the run’s key prefix.

**Against** “retries caused this collapse”: Strategy A uses **no** retries and still reaches zero completions. The primary overload failure mode here is pool wait vs client timeout, not retry amplification.

---

## 5. Bounded + jitter (~192 completions, ~3700 attempts) vs bounded/no-retry (~165)

### Numbers (**observed**, overload band)

| Metric | D none/bounded (3 reps) | E jitter/bounded (3 reps) |
| --- | --- | --- |
| Completions | 165, 167, 164 (med **165**) | 192, 194, 190 (med **192**) |
| Server commits | identical to completions | identical to completions |
| Attempts | 1000, 1000, 1000 | 3719, 3713, 3709 (med **3713**) |
| Amplification | 1.0 | ~3.71 |
| HTTP 503 | ~833–836 | ~3519–3527 |
| HTTP p99 | ~119–121 ms | ~118–120 ms |
| Logical p99 | ~119–121 ms | **~1323–1326 ms** |
| Schedule lag max | 1–40 ms | **~1208–1370 ms** |
| Missed arrivals | 0–10 | **~2709–2721** |
| Quiescent | yes | yes |

### Is +27 completions “meaningful”?

**Yes, as a measured useful-throughput delta under this exact config:** +27 median completions (**+16.4%** vs D), tight run-to-run ranges (D: 164–167; E: 190–194).

**Cost (**observed**):**

- **+2713** median attempts (~**100.5 extra attempts per extra completion**)  
- ~4× 503 responses  
- Logical-operation p99 worsens by **~11×** (retry/backoff + scheduling delay for rejected work)  
- Generator cannot sustain on-time arrivals (missed ≈ 2700; lag max &gt; 1 s)

**Against** “E is better reliability”: attempt/HTTP p99 look similar because most attempts are fast 503s; end-to-end logical latency and generator health are much worse. **Against** “retries fix overload”: without admission, B/C still complete **0**. E’s gain exists only **on top of** admission’s rejection valve.

Publication phrasing: *Under bounded admission at 2× hold capacity, full-jitter retries raised median client-confirmed completions from 165 to 192 while multiplying attempts by ~3.7 and inflating logical p99 from ~120 ms to ~1.3 s.*

---

## 6. Fresh processes and isolated financial data

**Observed:**

- **45 unique PIDs** for 45 cells; each JSON records `api_process.pid` and `api_process_stop`.  
- Orchestrator truncates the guarded laboratory database before each cell, then attributes commits with measured key prefix `e4-{run_id}-m-%`.  
- Client completions equal server commits for every quiescent success-path cell; overload A/B/C show 0/0.

**Limitation:** isolation is laboratory truncate + key prefix on a shared DB name `experiments`, not a separate physical database per cell. Destructive truncate is gated by `require_laboratory_database_url`.

---

## 7. Generator saturation and tail-latency reliability

| Cells | Generator pressure | Tail-latency guidance |
| --- | --- | --- |
| below A–D; near A,C,D; over D | Lag max typically ≤ few ms (occasional tens) | **Reliable** for HTTP/attempt p99 as service+reject latency |
| near B | One rep HTTP p99 **196 ms**, wait p99 **47 ms** | Completions intact; treat that rep’s tail as **mild contention**, not collapse |
| below/near/over **E** | Lag max ~1.2 s; thousands of missed arrivals at over | HTTP p99 (~118–123) still reflects fast 503/success path; **logical p99 is not** a pure backend service-time metric |
| over A | Lag low; all timeouts | p99 ≈ **client timeout**, not success-path hold time — publish as timeout/collapse behavior |
| over B/C | Lag max **2.9–6.0 s**; pool metrics often missing | **Do not** publish multi-second p99 as backend latency. Flag as **generator + overload contaminated** |

Open-loop scheduling remained the arrival model; saturation is recorded (lag/missed), not silently converted to closed-loop. Comparisons that depend on uncontaminated tails should prefer A/D (and near A) over B/C/E lag-storm cells.

---

## 8. Measured findings vs causal hypotheses

### Confirmed findings (**observed**)

1. True `holding_connection` checks out before sleep; corrected capacity ≈ 100 ops/s matches pool math far better than the preliminary pilot.  
2. Below/near pool capacity without admission: full completion, p99 ≈ 115–125 ms, client = server commits.  
3. Admission limit 4 caps peak pool at 4 and reduces completions whenever offer ≥ admission capacity.  
4. At 200/s without admission: zero client completions and zero measured commits; pool wait ≈ 2 s; clients time out at 250 ms.  
5. At 200/s with bounded admission: stable ~165 completions, p99 ~120 ms, quiescent.  
6. Bounded + jitter: +~27 completions vs bounded/none at ~3.7× attempts and ~1.3 s logical p99.  
7. Idempotency: 0 duplicates, 0 invariant violations in all 45 cells.  
8. Retries without admission do not restore completions under this overload (B/C still 0).

### Hypotheses (not fully isolated)

| Hypothesis | Support | Strongest counter-evidence |
| --- | --- | --- |
| Jitter uniquely caused overload failure | Weak | A (no retry) also goes to 0 at 200/s |
| Multi-second p99 under B/C is backend queueing alone | Weak | Schedule lag max multi-second; pool after often null |
| Admission “improves reliability” universally | Incomplete | Reduces completions below pool capacity when `max_inflight` binds |
| E’s extra completions are “free” | False | ~100 attempts per extra completion; logical p99 ↑ 11× |
| SIGKILL cells had silent commits | Unlikely for measured keys | Measured commit count 0; still must not call timeouts rollbacks |

---

## 9. Numbers and claims safe to publish

### Safe to publish (with the lab configuration stated)

- Corrected hold: checkout-before-sleep; theoretical **100 ops/s** with pool 10 × 100 ms.  
- Near ~85/s, no admission: **425/425** completions, p99 ~**116 ms**, peak pool **10**.  
- Over ~200/s, no admission, no retries: **0/1000** client completions, **0** measured commits, checkout wait ~**2.0 s**, client timeout **250 ms**.  
- Over ~200/s, bounded(4), no retries: median **165** completions, **835**× 503, p99 ~**121 ms**, quiescent.  
- Over ~200/s, bounded(4) + full jitter: median **192** completions, median **3713** attempts (~**3.7×**), logical p99 ~**1.32 s**.  
- Financial: **0** duplicate effects, **0** invariant violations across the corrected matrix.  
- Cold-start: **45** distinct PIDs; measured-key accounting.

### Must not publish without heavy qualification

- Preliminary pilot “~992 completions at 200/s with 100 ms hold.”  
- “Full jitter caused the outage.”  
- Multi-second p99 under B/C as pure server latency.  
- “Admission always increases reliability” / “retries are always bad.”  
- Any extrapolation to multi-host production SLOs or capacity planning.

### Explicit limitations for the article

- Single host; generator and API share CPU/event loop.  
- One uvicorn worker; process-local admission only.  
- Injected synthetic hold, not production query shapes.  
- Overload A force-killed while non-quiescent.  
- N = 3 reps per cell (directional confidence high; not a large statistical study).

---

## 10. Final publication verdict

## READY WITH QUALIFICATIONS

**Justification:** The corrected evidence set is internally consistent, isolated per cell, financially clean, and aligned with the true connection-hold model. It supports a defensible narrative that **reliability mechanisms (retries, admission) change overload behavior with measurable trade-offs**—especially that unrestricted open-loop load above connection-hold capacity can yield zero useful completions, while bounded admission preserves tail latency by rejecting work, and that retrying on top of admission can buy a modest completion increase at large attempt cost.

It does **not** support declaring a universal winner among retry/admission policies, nor treating contaminated collapse tails as backend gospel.

**Recommended article framing:** configuration-bound laboratory evidence; trade-offs over prescriptions; client timeout ≠ rollback; corrected hold semantics called out explicitly against the preliminary pilot defect.

---

*End of final publication evidence review — Experiment 004 corrected matrix.*
