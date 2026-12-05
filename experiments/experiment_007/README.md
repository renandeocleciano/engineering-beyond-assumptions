# Experiment 007 — Recovery Amplification, Circuit Breakers, and Durable Replay

**Question:** Can recovery mechanisms amplify an outage, overload a recovering
dependency, and delay completion of otherwise valid business operations?

**Status:** Recorded (READY WITH QUALIFICATIONS)

## Research questions

- Do immediate retries amplify HTTP load without improving logical completion?
- Does exponential backoff + full jitter change peak pressure and completion latency?
- What does a local Circuit Breaker protect, and what does it delay?
- Can independent HALF_OPEN probes form a recovery storm?
- Does coordinated probe admission change outcomes?
- Can blind DLQ replay recreate failure? Can controlled replay recover safely?
- Do transport-level successes prove business completion?

## Hypotheses

| ID | Claim |
| --- | --- |
| H1 | Immediate retries amplify load without increasing useful completions under outage |
| H2 | Backoff + jitter reduce synchronized pressure; may increase latency |
| H3 | Circuit Breakers reduce unnecessary calls; aggressive settings can delay recovery |
| H4 | Independent local breakers can collectively probe too hard in HALF_OPEN |
| H5 | Blind DLQ replay can reintroduce failure and amplify demand |
| H6 | Controlled replay with authorization + readiness is safer |
| H7 | Source↔downstream reconciliation is required; empty queues ≠ completion |

## Architecture

```text
Transaction API → PostgreSQL (payment + outbox)
        → Outbox Relay → RabbitMQ
        → Consumer (breaker / bulkhead / durable retry)
        → Downstream HTTP Financial Operations Service
        → Independent PostgreSQL (experiments_downstream)
```

Recovery: `retry_work` scheduling, DLQ parking, recovery controller, controlled replay.

## Downstream contract

`POST /downstream/operations` with stable `operation_id`. Idempotent on fingerprint;
conflicts return 409. Lab phases: healthy / unavailable / degraded / recovering /
commit_then_timeout / permanent_business_failure. Downstream metrics are authoritative
for received HTTP attempts.

## Circuit Breaker

States: `CLOSED` → `OPEN` → `HALF_OPEN`. Rejection schedules durable retry **without**
consuming the HTTP attempt budget. Optional PostgreSQL probe leases coordinate HALF_OPEN.

## Strategy matrix

| ID | Strategy |
| --- | --- |
| A | Immediate retry |
| B | Exponential backoff + full jitter |
| C | Local Circuit Breaker |
| D | Breaker + retry budget |
| E | Blind DLQ replay |
| F | Controlled DLQ replay |
| G | Multiple local breakers |
| H | Coordinated half-open admission |

## Reproduction

```bash
# Ensure lab Postgres + RabbitMQ are up, then:
python -m downstream.bootstrap
python -m consumer.bootstrap
python -m experiments.experiment_007.runner --scenarios A,B,C,D,E,F,G,H --repetitions 3
pytest -q tests/test_experiment_007_*.py
```

Results:

- Historical matrix (unchanged): `experiments/experiment_007/results/matrix/`
- Corrected multi-process / RabbitMQ / DLQ / UNKNOWN evidence: `experiments/experiment_007/results/corrected/`

```bash
python -m experiments.experiment_007.corrected_runner --scenarios G,H,R,D,U --repetitions 3
```

Remediation write-up: [`docs/experiment-007-remediation-evidence.md`](../../docs/experiment-007-remediation-evidence.md).

## Key measured outcomes (matrix, 3 reps)

- **A:** attempt amplification ≈ 5.0 with **0** completions — retries burned budget during outage.
- **B:** amplification ≈ 4.9–5.0 with **2–5** completions — backoff preserved some budget into recovery.
- **C/D:** amplification ≈ 1.25 with **12/12** completions — breaker cut HTTP pressure.
- **E:** blind replay amplified HTTP while remaining unhealthy; **0** completions.
- **F:** controlled replay rejected while unhealthy, then completed authorized ops.
- **G/H:** both completed 16/16 at amplification ≈ 1.75 in this lab config (coordination delta inconclusive).

## Limitations

- Single-host laboratory; classic RabbitMQ queues.
- Downstream is a simulated reporting effect, not settlement.
- Aggregate-version gap handling is supplemental, not full ordering.
- Do not over-claim production optimality.

## Evidence

- ADR: [`docs/adr/0008-recovery-policies-circuit-breakers-durable-replay.md`](../../docs/adr/0008-recovery-policies-circuit-breakers-durable-replay.md)
- Technical report: [`docs/experiment-007-technical-evidence-report.md`](../../docs/experiment-007-technical-evidence-report.md)
