# Experiment 005 — External provider uncertainty

**Research question:** What happens when our application is idempotent, but the
external payment provider is not—and a successful charge becomes unknown because
the response never arrives?

**Money disclaimer:** Fictional laboratory units only. Not a payment product.
No Stripe/Adyen/PayPal. No real credentials.

## Hypotheses

1. Local idempotency does not guarantee exactly-once external charges.
2. Blind retry after a lost post-commit response can double-charge.
3. Status lookup before retry can recover when visibility is immediate.
4. `NOT_FOUND` during delayed visibility is not proof of non-execution.
5. Durable `UNKNOWN` + conservative reconciliation avoids unsafe resubmission at
   the cost of resolution latency and possible escalation.

## Architecture

```text
Client → Transaction API (DB: experiments)
              │ HTTP
              ▼
     Provider simulator (DB: experiments_provider)
```

Cross-system communication is HTTP only. Direct DB inspection is laboratory audit
only.

## Payment state machine

`CREATED → SUBMITTING → SUCCEEDED | FAILED | UNKNOWN → RECONCILING → …`

`SUCCEEDED` does not transition back to `UNKNOWN`/`FAILED`. Timeouts become
`UNKNOWN`, never inferred failure.

## Recovery strategies

| Strategy | Behavior |
| --- | --- |
| `blind_retry` | Unsafe laboratory baseline: charge again after ambiguity |
| `lookup_then_retry` | Lookup by merchant reference; unsafe `NOT_FOUND` retry when selected |
| `conservative` | Persist `UNKNOWN`; reconcile later; do not charge again |
| `provider_idempotent` | Comparative control with provider-enforced idempotency key |

## Reconciliation decision table

| Provider observation | Local action |
| --- | --- |
| One confirmed charge | Mark `SUCCEEDED` |
| Multiple charges for one reference | `MANUAL_REVIEW`, record all IDs |
| `NOT_FOUND` (possibly delayed visibility) | Keep `UNKNOWN`, schedule retry |
| Lookup timeout / unavailable | Keep `UNKNOWN`, schedule retry |
| Recovery horizon exhausted | `MANUAL_REVIEW` |

## Reproduction

```bash
# Databases (API + provider)
docker compose up -d db
export DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments
export PROVIDER_DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments_provider
.venv/bin/alembic upgrade head
.venv/bin/python -m provider.bootstrap

# Single scenario
.venv/bin/python -m experiments.experiment_005.runner \
  --scenario blind_retry_lost_response \
  --output-dir experiments/experiment_005/results

# Comparison matrix (≥3 reps preferred)
.venv/bin/python -m experiments.experiment_005.runner \
  --matrix --repetitions 3 \
  --output-dir experiments/experiment_005/results

.venv/bin/python -m experiments.experiment_005.analysis \
  experiments/experiment_005/results/matrix
```

## Metrics

Business: logical intentions, provider charges, duplicates, unknown/manual states.  
HTTP: charge requests, status lookups, timeouts.  
Recovery: reconciliation latency (p50/p95/p99 with sample-size notes), escalations.

Never treat client-acknowledged success as provider-committed success.

## Measured results (matrix, 3 reps)

| Scenario | Provider charges | Duplicates | Local outcome |
| --- | --- | --- | --- |
| Blind retry after lost response | 2 | 1 | `MANUAL_REVIEW` |
| Lookup before retry | 1 | 0 | `SUCCEEDED` |
| Delayed visibility + unsafe NOT_FOUND retry | 2 | 1 | `MANUAL_REVIEW` |
| Delayed visibility + conservative | 1 | 0 | `SUCCEEDED` |
| Provider-enforced idempotency | 1 | 0 | `SUCCEEDED` |

JSON evidence: `results/matrix/` (historical). Analysis: `results/matrix/analysis.json`.  
Corrected remediation evidence: `results/corrected/` (repeated provider-idempotent
submissions + post-success discrepancy detection; metrics schema v2).  
Independent audit: [`docs/experiment-005-final-publication-evidence.md`](../../docs/experiment-005-final-publication-evidence.md).  
Remediation report: [`docs/experiment-005-remediation-evidence.md`](../../docs/experiment-005-remediation-evidence.md).

## Known limitations

- Application-level lost-response simulation (server delay past client timeout),
  not a kernel-level network partition.
- Provider semantics are fictional and intentionally non-idempotent by default.
- Exactly-once external effects are **not** claimed when the provider contract
  cannot support them.
- Laboratory endpoints require `EXPERIMENT_005_LAB` / `PROVIDER_LAB`.

## ADR

See [`docs/adr/0006-external-provider-uncertainty-and-reconciliation.md`](../../docs/adr/0006-external-provider-uncertainty-and-reconciliation.md).
