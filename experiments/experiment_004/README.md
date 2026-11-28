# Experiment 004 — When Retries Become the Outage

**Status:** remediated + corrected matrix (2026-11-28)

**Question:** When do retry policies increase useful completions, when do they amplify overload, and how does admission control change the balance between latency, throughput, and rejection?

**Money disclaimer:** Fictional laboratory units only. Not a payment product.

## Critical root cause — connection-hold capacity paradox

The preliminary `results/pilot/` overload cells reported ~992 completions in 5 s at 200 offered ops/s with a “100 ms `holding_connection`” delay and a pool of 10. That throughput (~198/s) contradicted the theoretical bound:

`pool_capacity / hold_s = 10 / 0.1 = 100 ops/s`

### Confirmed cause

SQLAlchemy `Session()` does **not** check out a DBAPI connection until the first use of `session.connection()` / SQL.

The original injection was:

```python
with SessionLocal() as session:
    time.sleep(delay)  # no checkout yet
    yield session
```

So the sleep held a **threadpool worker**, not a pooled connection. The mode name was wrong.

### Fix

- `holding_connection`: call `session.connection()` then sleep (true pool hold).
- `session_created_before_checkout`: preserves the original (misnamed) behavior for comparison.
- `before_db`: sleep before opening a Session.

Evidence: unit tests in `tests/test_experiment_004_connection_hold.py`; corrected matrix peak pool utilization and hold-duration histograms.

## Corrected architecture

```text
orchestrate.py (cold-start per cell)
  truncate lab DB (guarded)
  start uvicorn (tracked PID) → health + lab config check
  open-loop generator (bounded attempts/connections)
  drain until admission_inflight=0 and pool checked_out=0
  per-run measured key accounting (e4-{run_id}-m-*)
  reconcile → stop tracked PID
```

## Latency modes

| Mode | Behavior |
| --- | --- |
| `off` | No delay |
| `before_db` | Sleep before Session |
| `session_created_before_checkout` | Legacy pilot sleep (no checkout) |
| `holding_connection` | Eager checkout, then sleep |

## Retry policies

| Name | Behavior |
| --- | --- |
| `none` | Single attempt |
| `immediate` | Up to 4 attempts, no delay |
| `exponential` | Exponential backoff |
| `full_jitter` | Full jitter within exponential cap |
| `deadline` | Full jitter + logical deadline |

Metric semantics **v2**: `retry_budget_exhausted` never counts first-attempt failures of a no-retry policy. See `logical_operations` in corrected JSON.

## Admission control (lab mode)

Process-local only (`bounded` → 503, `bounded_wait` → 429). Applied **before** DB checkout. Permits released in `finally`.

## Reproduction (corrected)

```sh
export DATABASE_URL='postgresql+psycopg://experiments:experiments@localhost:5434/experiments'

# Pilot (3 cells, 1 rep)
python -m experiments.experiment_004.orchestrate \
  --output-dir experiments/experiment_004/results/corrected/pilot \
  --pilot-only --preferred-port 8010 \
  --latency-ms 100 --pool-size 5 --max-overflow 5 --pool-timeout 2

# Full matrix (below/near/over × A–E × 3 reps)
python -m experiments.experiment_004.orchestrate \
  --output-dir experiments/experiment_004/results/corrected/matrix \
  --repetitions 3 --preferred-port 8010 \
  --latency-ms 100 --pool-size 5 --max-overflow 5 --pool-timeout 2
```

Theoretical hold capacity with these settings: **100 logical ops/s**.

## Corrected matrix results (median of 3 reps)

Configuration: true `holding_connection` 100 ms, pool 5+5, attempt timeout 250 ms, cold-start per cell, measured-key accounting. Violations **0**, duplicates **0** in every cell.

| Cell | Completed | Attempts | Server commits | p99 HTTP wall (ms) | Quiescent |
| --- | ---: | ---: | ---: | ---: | --- |
| below-A-none-off | 200 | 200 | 200 | ~116 | yes |
| below-B-immediate-off | 200 | 200 | 200 | ~116 | yes |
| below-C-full_jitter-off | 200 | 200 | 200 | ~116 | yes |
| below-D-none-bounded | 160 | 200 | 160 | ~117 | yes |
| below-E-full_jitter-bounded | 169 | 311 | 169 | ~118 | yes |
| near-A-none-off | 425 | 425 | 425 | ~116 | yes |
| near-B-immediate-off | 425 | 425 | 425 | ~125 | yes |
| near-C-full_jitter-off | 425 | 425 | 425 | ~118 | yes |
| near-D-none-bounded | 168 | 425 | 168 | ~120 | yes |
| near-E-full_jitter-bounded | 195 | 1330 | 195 | ~121 | yes |
| over-A-none-off | 0 | 1000 | 0 | ~255 | **no** |
| over-B-immediate-off | 0 | ~1107 | 0 | ~4179 | **no** |
| over-C-full_jitter-off | 0 | ~1122 | 0 | ~3960 | **no** |
| over-D-none-bounded | 165 | 1000 | 165 | ~121 | yes |
| over-E-full_jitter-bounded | 192 | ~3713 | 192 | ~119 | yes |

Loads: below≈40/s, near≈85/s, over≈200/s (5 s measure).

### Interpretation (corrected)

1. **Below/near capacity**, retries do not harm completions when the schedule fits the true hold bound.
2. **Above capacity without admission**, even `none` collapses to zero client completions: pool checkout waits (~2 s `pool_timeout`) exceed the client attempt timeout; peak pool = 10; hundreds of pool timeouts.
3. **Retries without admission under overload** increase attempts and inflate measured tails (including generator-side delay); they do **not** restore useful completions here.
4. **Bounded admission** keeps p99 near the hold time and produces stable useful throughput (~165/s worth of completions over 5 s at over load) by rejecting excess work—fewer successful business operations than an unsaturated system, but far more than an overloaded collapse.
5. **Admission + jittered retries** can raise completions slightly versus admission alone (retrying 503s) while multiplying attempt count—trade-off, not a universal win.
6. **Idempotency held** across all corrected cells.

## Preliminary evidence

`results/pilot/` remains on disk as historical evidence with known measurement defects. See `results/README.md`. Do not mix preliminary numbers into corrected claims.

## Quality gates (remediation)

- Ruff / Mypy: clean
- Alembic: `003 (head)`
- Pytest: **62 passed** × 2
- Corrected matrix: 45 cells, 0 financial violations, 0 duplicate effects

## Remaining limitations

- Generator and API share one host (CPU/event-loop contention possible under overload).
- Overload cells without admission may require SIGKILL and report `quiescent=false`; server commits can be zero when workers die waiting on the pool.
- Multi-second HTTP-wall p99 under retry storms still mixes backend queueing with client runtime delay; use `timeout_overshoot_ms` and `schedule_lag_ms` to separate artifacts.
- Admission is process-local, not a cluster rate limiter.
- Not production capacity guidance.

## GO / NO-GO

**GO WITH QUALIFICATIONS** for publication that is explicit about: true connection hold, cold-start isolation, client-vs-server outcomes, and admission as a latency/throughput/rejection trade-off—not a universal winner.

## ADR

[0005-overload-retries-admission.md](../../docs/adr/0005-overload-retries-admission.md)
