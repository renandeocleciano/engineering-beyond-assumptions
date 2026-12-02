# Experiment 005 — Technical Evidence Report

**Baseline SHA (pre-implementation):** `6e9b29cb8693bc1d93a5d21f4256b70a3b67c984`  
**Evidence set:** `experiments/experiment_005/results/`  
**Working tree:** dirty (Experiment 005 implementation uncommitted)  
**Date:** 2026-12-02 (local)

> Fictional laboratory money only. No real payment processors or credentials.

## A. Executive Summary

Experiment 005 adds an independent payment-provider simulator (separate FastAPI
process + `experiments_provider` PostgreSQL database) and a local
`PaymentOperation` state machine with durable `UNKNOWN` recovery.

Measured matrix (3 repetitions × 5 cells):

| Scenario | Strategy | Provider charges | Duplicates | Final local |
| --- | --- | --- | --- | --- |
| Blind retry after lost response | `blind_retry` | 2 | 1 | `MANUAL_REVIEW` |
| Lookup before retry | `lookup_then_retry` | 1 | 0 | `SUCCEEDED` |
| Delayed visibility + unsafe NOT_FOUND retry | `lookup_then_retry` | 2 | 1 | `MANUAL_REVIEW` |
| Delayed visibility + conservative | `conservative` | 1 | 0 | `SUCCEEDED` |
| Provider-enforced idempotency | `provider_idempotent` | 1 | 0 | `SUCCEEDED` |

**Key observation:** local idempotency and a balanced local ledger do not prevent
duplicate external charges when the provider is non-idempotent and the caller
retries after an ambiguous timeout.

## B. Architecture

```text
Client → Transaction API (DB: experiments)
              │ HTTP only
              ▼
     Provider simulator (DB: experiments_provider)
```

- Migration `004_create_payment_operations` adds payment tables on the API DB.
- Provider schema is bootstrapped independently (`python -m provider.bootstrap`).
- No local SQL transaction is held across the provider HTTP call.
- Laboratory fault injection requires `PROVIDER_LAB` / `EXPERIMENT_005_LAB`.

ADR: [`docs/adr/0006-external-provider-uncertainty-and-reconciliation.md`](adr/0006-external-provider-uncertainty-and-reconciliation.md).

## C. Failure Reproduction

Blind-retry sequence (all 3 matrix reps):

1. Local payment intent committed (`CREATED` → `SUBMITTING`).
2. Provider commits charge under `lose_response`.
3. Provider stalls past client timeout (`PROVIDER_HTTP_TIMEOUT_S=0.15`).
4. Local state becomes `UNKNOWN`.
5. Unsafe strategy charges again without lookup.
6. Provider has **2** committed charges for one merchant reference.
7. Local audit observes both and escalates to `MANUAL_REVIEW`.

Evidence: `results/matrix/blind_retry_lost_response-r{1,2,3}.json`.

## D. Recovery Results

- **Lookup before retry (immediate visibility):** recovers the original charge;
  duplicates = 0; status = `SUCCEEDED` (3/3).
- **Unsafe NOT_FOUND under delayed visibility:** false-negative lookup → second
  charge → duplicates = 1 (3/3).
- **Conservative reconciliation under delayed visibility:** keeps `UNKNOWN`,
  waits for visibility, resolves with one charge (3/3).
- **Provider idempotency control:** same logical key does not create a second
  charge after lost response + recovery (3/3).

## E. Financial Evidence

For blind retry and delayed-visibility unsafe cells, financial invariant checks
report `duplicate_external_charges=1` while `logical_payment_intentions=1`.
Local payment operation count remains 1 — local uniqueness does not conceal the
external discrepancy from audit.

## F. Concurrency and Crash Evidence

Automated tests cover:

- Concurrent same idempotency key → one local payment operation.
- Concurrent reconciliation workers → one terminal `SUCCEEDED`.
- Crash after provider commit / before local result → reconciliation recovers.
- Provider unavailable → bounded attempts then `MANUAL_REVIEW`.

## G. Performance and Recovery

Correctness-first experiment. Submit latencies include intentional timeout stalls
(~150 ms client timeout) and are not throughput claims. Reconciliation latency
histograms are recorded per cell; sample sizes are small (single payment per
cell), so p99 is marked unstable where applicable.

## H. Quality Gates

Environment:

- Python 3.13.11
- FastAPI 0.165.0
- SQLAlchemy 2.1.9
- PostgreSQL 17.11
- Alembic head: `004`

Commands:

```text
ruff check app provider experiments tests alembic  → pass
mypy app provider experiments tests alembic         → pass
alembic current / heads                             → 004
pytest (run 1)                                      → 89 passed
pytest (run 2)                                      → 89 passed
```

Exp005-focused tests: 27 passed (provider, payments, reconciliation, states).

## I. Limitations

- Lost responses are simulated by application-level delay past client timeout,
  not kernel network partitions.
- Provider contracts are fictional and intentionally weak by default.
- Laboratory `include_hidden` lookups exist for audit; production-like
  reconciliation does not treat delayed absence as non-execution.
- Exactly-once external effects are **not** promised without provider
  idempotency or authoritative status semantics.
- No LinkedIn article / cover image (per experiment charter).

## J. Publication Claims

| Claim | Classification |
| --- | --- |
| Local idempotency ≠ exactly-once external charge | **SUPPORTED** |
| Blind retry after lost post-commit response can double-charge | **SUPPORTED** |
| Lookup-before-retry can recover when visibility is immediate | **SUPPORTED** |
| NOT_FOUND during delayed visibility is not proof of non-execution | **SUPPORTED** |
| Conservative UNKNOWN + reconciliation avoids unsafe resubmit | **SUPPORTED** |
| Provider-enforced idempotency prevents duplicate charges | **SUPPORTED** (simulator control) |
| Results generalize to Stripe/Adyen/PayPal | **NOT SUPPORTED** |
| Application delay equals real network partition testing | **NOT SUPPORTED** |

## K. Final Verdict

**READY WITH QUALIFICATIONS**

Qualifications: application-level fault injection; fictional provider semantics;
single-machine laboratory evidence; uncommitted working tree at report time.
Publication may proceed if claims stay within the supported set above.

## Reproduction

```bash
docker compose up -d db
export DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments
export PROVIDER_DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments_provider
.venv/bin/alembic upgrade head
.venv/bin/python -m provider.bootstrap
.venv/bin/python -m experiments.experiment_005.runner --matrix --repetitions 3 \
  --output-dir experiments/experiment_005/results
.venv/bin/pytest -q
```
