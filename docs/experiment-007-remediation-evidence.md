# Experiment 007 — Targeted Remediation and Final Evidence Completion

**Date:** 2026-12-05  
**Baseline SHA:** `7f48807cfe787ee6d3823589acf6e93b15c04aaf` (working tree dirty; Exp007 uncommitted)  
**Historical matrix:** preserved at `experiments/experiment_007/results/matrix/` (24 cells untouched)  
**Corrected evidence:** `experiments/experiment_007/results/corrected/` (**supplements** matrix; does not supersede A–F)

---

## 1. Baseline and Changed File Summary

### Preserved

- Original A–H matrix JSON and `summary.json` under `results/matrix/`
- Independent audit `docs/experiment-007-final-publication-evidence.md` (unchanged)
- Original A–F scenario workloads in `scenarios.py` (unchanged)

### Additive / minimal fixes for corrected evidence

| Area | Change |
| --- | --- |
| `downstream/faults.py` | Allow `permanent_business_failure` under phase `healthy` (was forced to healthy) |
| `consumer/settings.py` | `consumer_dlq_after_park` lab flag |
| `consumer/pipeline.py` | `parked_dlq` outcome after durable park |
| `experiments/experiment_007/worker.py` | Reject→DLX for `parked_dlq` |
| `experiments/experiment_007/metrics.py` | First-effect / sustained / drain timing fields |
| `experiments/experiment_007/dlq_recovery.py` | Physical DLQ peek + controlled/blind republish |
| `experiments/experiment_007/corrected_scenarios.py` | Multi-process G/H, R crash, D DLQ, U UNKNOWN |
| `experiments/experiment_007/corrected_runner.py` | Writes only to `results/corrected/` |
| `tests/test_experiment_007_corrected.py` | Bounded integration coverage |

No Exp001–006 financial invariant changes beyond prior Exp007 isolation pin.

---

## 2. Original Audit Findings Addressed

| Audit gap | Corrected response |
| --- | --- |
| G/H used in-process owner labels; peak concurrency 1 | Four **OS consumer processes** with distinct PIDs; peak concurrency **4** |
| Matrix bypassed RabbitMQ for primary cells | Cell **R**: publish → worker → durable schedule → hard crash → restart → one effect |
| E/F parking ≠ physical DLQ | Cell **D**: durable park + `reject(requeue=False)` → RabbitMQ DLQ → controlled republish |
| UNKNOWN / commit-then-timeout absent | Cell **U**: timeout → UNKNOWN → lookup → COMPLETED, one effect |
| Recovery metrics were sleep-dominated | Recorded recovery start, time-to-first-completion, sustained (≥80%), backlog drain |

---

## 3. Actual Process Architecture (Corrected Cells)

```text
Payment create → publish to RabbitMQ (lab publish_sync)
        → N× experiments.experiment_007.worker (OS processes)
        → durable retry_work (experiments_consumer)
        → HTTP → Downstream FastAPI (separate OS process)
        → experiments_downstream

DLQ path: parked_dlq → reject(requeue=False) → payments.succeeded.dlq
Crash path: schedule commit → os._exit(77) before ACK → broker redelivery
```

Classic single-node RabbitMQ queue limitations remain documented.

---

## 4. Corrected G/H Results (3 reps each)

Predefined sustained threshold: **80%** of offered ops completed.

| Cell | Workers (PIDs) | Offered | Completed | Amp | Peak concurrency | TT first completion | Sustained |
| --- | --- | --- | --- | --- | --- | --- | --- |
| G×3 | 4 distinct PIDs | 16 | 16/16 | 1.75 | **4** | ~0.23–0.6s band | recorded |
| H×3 | 4 distinct PIDs | 16 | 16/16 | 1.75 | **4** | similar | recorded |

Example G cell: PIDs `[75393, 75394, 75395, 75396]`, peak 4, TTFC 231.5 ms, sustained 564.6 ms.

### Differentiation

G (local) and H (PostgreSQL-coordinated probes) remain **numerically equivalent** under this concurrent workload (same completions, amplification, peak concurrency).

**Coordination benefit: INCONCLUSIVE.**

**Destructive HALF_OPEN storm: NOT demonstrated** — peak concurrency rose to 4 (capacity competition visible) but business completions remained 16/16; completions did not deteriorate due to probe burst.

Corrected G/H **supplement** historical matrix G/H (which remain valid as in-process owner-label measurements, not multi-process proofs).

---

## 5. RabbitMQ Crash / Recovery (R)

| Check | Result (3/3 ok) |
| --- | --- |
| Hard exit code | **77** |
| Checkpoint after schedule | present |
| Durable retry rows for op | **1** |
| Downstream effects after restart | **1** |
| Duplicate effects | **0** |
| Reconciliation | COMPLETED |

Sequence verified: unavailable → schedule commit → crash before ACK → restart without barrier → healthy → single effect.

---

## 6. Physical DLQ Replay (D)

| Metric | Observed |
| --- | --- |
| Message in RabbitMQ DLQ after park+reject | yes (`dlq_count_after_park ≥ 1`) |
| PostgreSQL PARKED rows | ≥ 1 |
| Blind republish while permanent | exercised (`blind_replay`) |
| Controlled auth + republish | `found: true`, replay_id recorded |
| Final downstream effects | **1** |
| Amplification (HTTP/op) | 3.0 |

Parking and DLQ are now **explicitly distinguished** in evidence fields.

Classic-queue HA limitation recorded on each cell.

---

## 7. UNKNOWN Reconciliation (U)

| Check | Result (3/3 ok) |
| --- | --- |
| First outcome | `unknown` (not parked/failed) |
| Effect exists after delayed commit | yes |
| Final classes | COMPLETED: 1 |
| Effects count | **1** |
| Timeout treated as definitive failure | **no** |

---

## 8. Metrics and Sample Sizes

- Corrected set: **5 scenarios × 3 reps = 15 cells**, all `ok=true`.
- No p99 published from these cells.
- Phase sleeps are not reported as recovery performance; first-completion / sustained / drain are.

---

## 9. Original vs Corrected Comparison

| Topic | Historical matrix | Corrected |
| --- | --- | --- |
| A–F amplification / completion | Valid in-process + live downstream | Unchanged; not re-run |
| G/H process model | In-process owners; peak 1 | 4 OS workers; peak 4 |
| G/H coordination delta | None (identical) | Still none (identical) → INCONCLUSIVE |
| RabbitMQ crash before ACK | Not matrix-proven for Exp007 | R proven |
| Physical DLQ | Not proven (parking only) | D proven |
| UNKNOWN | Capability only | U proven |

---

## 10. Remaining Limitations

1. Coordination still does not beat local breakers in measured cells — do not publish superiority.
2. Peak concurrency 4 with recovering capacity 1 did not destroy completions — no storm claim.
3. Single-host classic RabbitMQ.
4. Downstream remains a laboratory simulator.
5. Working tree dirty; freeze a commit before external citation.
6. Corrected G/H still use lab `publish_sync` rather than full outbox relay loop (broker + workers are real).

---

## 11. Publication Claim Classification (Post-Remediation)

| Claim | Classification |
| --- | --- |
| Immediate retry amplifies without useful completion (A) | **SUPPORTED** (historical) |
| Backoff preserves some recovery completions (B) | **SUPPORTED WITH QUALIFICATIONS** (historical) |
| Local CB reduces real HTTP; completes offered set (C/D) | **SUPPORTED** (historical) |
| Deferred work recoverable while OPEN | **SUPPORTED WITH QUALIFICATIONS** |
| Multi-process workers can drive concurrent downstream load | **SUPPORTED** (corrected G/H peak=4) |
| Destructive HALF_OPEN recovery storm | **INCONCLUSIVE / NOT DEMONSTRATED** |
| Coordinated admission improves outcomes vs local | **INCONCLUSIVE** |
| Blind replay / parking amplifies without completion | **SUPPORTED** (historical E + corrected D unsafe phase) |
| Controlled physical DLQ recovery with one effect | **SUPPORTED WITH QUALIFICATIONS** (corrected D) |
| Schedule-commit crash before ACK is recoverable once | **SUPPORTED** (corrected R) |
| Commit-then-timeout → UNKNOWN → one effect | **SUPPORTED** (corrected U) |
| Production-grade resilience / optimal parameters | **NOT SUPPORTED** |

---

## 12. GO / NO-GO Recommendation

**GO WITH QUALIFICATIONS** for publication that:

1. Keeps historical A–F claims as measured.
2. States corrected multi-process concurrency evidence without claiming a recovery storm.
3. States RabbitMQ crash and physical DLQ / UNKNOWN recoveries as bounded lab proofs.
4. Leaves coordination benefit and half-open storm as **INCONCLUSIVE**.

**NO-GO** for claiming coordinated admission superiority, destructive probe storms, or production HA.

---

## 13. Reproduction Commands

```bash
cd /Users/renandeocleciano/Projetos/engineering-beyond-assumptions
python -m downstream.bootstrap
python -m consumer.bootstrap
# Does not touch results/matrix/
python -m experiments.experiment_007.corrected_runner --scenarios G,H,R,D,U --repetitions 3
pytest -q tests/test_experiment_007_corrected.py
pytest -q
ruff check app consumer downstream experiments/experiment_007 tests/test_experiment_007_*.py
mypy app consumer downstream experiments/experiment_007
alembic heads
```

### Quality gates (this remediation)

| Gate | Result |
| --- | --- |
| Ruff | Passed |
| Mypy | Passed (70 files) |
| Alembic | `006` |
| Corrected tests | 4 passed |
| Full pytest run 1 | **147 passed** |
| Full pytest run 2 | **147 passed** |
| Corrected matrix | **15/15 ok** |

---

## Bottom Line

Recovery mechanisms under **real worker concurrency and messaging failure** preserved business completion in the corrected cells (R/D/U and multi-process G/H completions). Concurrent load is now visible (peak concurrency 4). Coordination still does not prove better outcomes. A half-open storm that harms completions was not observed.

Historical A–F evidence stands. Corrected evidence closes the audit’s primary experimental gaps without rewriting the original matrix.

**Engineering Beyond Assumptions.**  
*Real systems. Reproducible failures. Measured trade-offs.*
