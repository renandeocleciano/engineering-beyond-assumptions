# Experiment 005 — Remediation Evidence

**Baseline SHA (pre-Exp005):** `6e9b29cb8693bc1d93a5d21f4256b70a3b67c984`  
**Audit driving this work:** `docs/experiment-005-final-publication-evidence.md`  
**Original matrix (preserved):** `experiments/experiment_005/results/matrix/`  
**Corrected evidence:** `experiments/experiment_005/results/corrected/`  
**Alembic head after remediation:** `005`

> Fictional laboratory money only. No real payment processors.

---

## 1. Original risks

Independent audit flagged three publication-blocking weaknesses:

1. **Expired `SUBMITTING` lease reclaim** could authorize another non-idempotent charge while the original provider request might still be in flight.
2. **Reconciliation short-circuited on `SUCCEEDED`**, so late external duplicates were invisible to that path.
3. **Provider-idempotency matrix cells issued only one HTTP charge submission**, so retry deduplication was not demonstrated.

Secondary gaps: undercounted status lookups; Exp005 does not post to the Exp002 ledger.

---

## 2. Root causes confirmed in code

| Risk | Root cause |
| --- | --- |
| Lease reclaim | `claim_for_submission` treated expired `SUBMITTING` like reclaimable ownership and could move UNKNOWN→SUBMITTING for retries without distinguishing “may already have been dispatched.” |
| Post-success blindness | `reconcile_payment` returned `already_succeeded` before any provider lookup. |
| Idempotency matrix | Strategy `provider_idempotent` persisted UNKNOWN then reconciled — never issued a second provider POST. |
| Metric undercount | Runner counted only `/reconcile` polls, not `ProviderClient` calls. |

---

## 3. Exact implementation changes

### Schema (migration `005`)

- `payment_submission_attempts` — durable CLAIMED → DISPATCHED → COMPLETED|ABANDONED
- `payment_operations.external_discrepancy_status` — `none|open|acknowledged` (independent of payment outcome)
- `payment_external_discrepancies` — open discrepancy records (partial unique on open)

### Submission safety (`app/payments/submissions.py`)

- Initial claim only from `CREATED`.
- **Before HTTP:** `mark_attempt_dispatched` commits (call may be in flight afterward).
- **Expired `SUBMITTING`:** `abandon_expired_submission` → `UNKNOWN` + schedule reconcile; attempts → `ABANDONED`. **No resubmit.**
- Laboratory explicit resubmit (`claim_for_lab_resubmit`) only for intentional unsafe strategies (`blind_retry` / `lookup_then_retry`) after known UNKNOWN — not lease reclaim.

### Post-success audit (`audit_external_charges`)

- Ordinary provider reference lookup (**no** `include_hidden`).
- Keeps `SUCCEEDED` terminal.
- Records newly observed charge IDs; if count > 1 → open discrepancy for manual review.
- No refund/reversal; no second local settlement effect.

### Metrics v2 (`app/payments/metrics.py` + instrumented `ProviderClient`)

Separates charge submissions, status lookups, timeouts, and purpose tags:
`normal_submission`, `blind_retry`, `lookup_before_retry`, `scheduled_reconciliation`, `post_success_audit`, `laboratory_inspection`.

### Accounting boundary

Documented on models/audit: **PaymentOperation is not Exp002 ledger settlement.** External charges and duplicates are tracked separately.

---

## 4. Lease-expiration safety proof

**Source guarantee:** expired `SUBMITTING` cannot obtain a new charge authorization via `claim_for_submission`; it becomes UNKNOWN for reconciliation.

**Tests (`tests/test_experiment_005_remediation.py`):**

- Lease expires → Worker B gets `SubmissionNotAuthorized` / reconcile required; attempts ABANDONED.
- Worker B blocked while Worker A holds active lease.
- Provider commits after ownership lost → reconcile resolves single charge without a second submission from reclaim.
- Crash after claim before HTTP leaves CLAIMED attempt (not silently recharged).
- Stale success apply after reconcile does not duplicate observed charges.

---

## 5. Post-success duplicate-detection evidence

**Corrected cells** `post_success_discrepancy-r{1,2,3}.json` (n=3):

| Field | Value (all reps) |
| --- | --- |
| HTTP submissions | 2 |
| Provider charges | 2 |
| Duplicates | 1 |
| Final payment status | `SUCCEEDED` |
| External discrepancy | `open` |
| Audit action | `discrepancy_open` |
| Status lookups | ≥1 (`post_success_audit`) |

Delayed-visibility detection covered by test `test_post_success_delayed_visibility_then_detect` (ordinary API; detection after visibility delay).

---

## 6. Provider idempotency repeated-submission evidence

**Corrected cells** `provider_idempotent_repeated-r{1,2,3}.json` (n=3):

| Field | Value (all reps) |
| --- | --- |
| HTTP submissions | **2** |
| Provider committed charges | **1** |
| Idempotency replays | **1** |
| `second_submission_same_charge_id` | **true** |
| Duplicates | 0 |
| Timeouts | 1 (first lose_response) |
| Final status after reconcile | `SUCCEEDED` |

This replaces the insufficient original matrix cell for the retry-dedup claim. Original `results/matrix/provider_idempotent_control-*.json` remains historical and **must not** be cited as repeated-submission proof.

---

## 7. Corrected metrics

Evidence schema version **2**. Example purposes from instrumentation tests / corrected runs:

- `charge:normal_submission`, `charge:blind_retry`
- `lookup:lookup_before_retry`, `lookup:scheduled_reconciliation`, `lookup:post_success_audit`
- `laboratory_include_hidden_lookups` counted separately when used

Do not publish p99 from single-operation cells.

---

## 8. Regression-test results

| Gate | Result |
| --- | --- |
| Ruff | pass |
| Mypy | pass |
| Alembic | `005 (head)` |
| Exp005-focused tests | **37 passed** |
| Full pytest run 1 | **99 passed** |
| Full pytest run 2 | **99 passed** |
| Original matrix JSON | **unchanged** (not rewritten) |

---

## 9. Remaining limitations

- Lost responses remain application-level stalls past client timeout.
- Provider idempotency is simulator-enforced, not a commercial gateway contract.
- Post-success detection uses ordinary visibility; delayed visibility postpones discovery.
- Explicit laboratory unsafe resubmit paths (`blind_retry` / unsafe lookup-then-retry) still exist for the research baseline and are labeled unsafe.
- Exp005 still does not integrate Exp002 double-entry ledger settlement.
- Lease abandon + reconcile cannot invent provider authority that does not exist.

---

## 10. Publication claim assessment (post-remediation)

| Claim | Classification |
| --- | --- |
| Local idempotency ≠ one external charge | **SUPPORTED** (original matrix) |
| Blind retry can duplicate | **SUPPORTED** (original matrix) |
| Lookup-before-retry avoids dup when immediately visible | **SUPPORTED** |
| NOT_FOUND under delayed visibility can conceal a commit | **SUPPORTED** |
| Conservative UNKNOWN avoids unsafe resubmit | **SUPPORTED** |
| Expired lease must not authorize another charge | **SUPPORTED** (remediation + tests) |
| Late external duplicates detectable after local success | **SUPPORTED** (corrected cells + tests) |
| Provider idempotency deduplicates **repeated** submissions | **SUPPORTED** (corrected cells only; not original matrix) |
| Exactly-once without authoritative provider semantics | **NOT SUPPORTED** |
| Commercial gateway generalization | **NOT SUPPORTED** |
| Exp002 ledger proves provider uniqueness | **NOT SUPPORTED** |

---

## 11. GO / NO-GO recommendation

### GO WITH QUALIFICATIONS

Publish Experiment 005 using:

- Original matrix for blind-retry / lookup / delayed-visibility contrast.
- **Corrected** evidence for provider-idempotent repeated submission and post-success discrepancy detection.
- Remediation guarantees for lease expiry → reconcile.

Cite this document alongside `docs/experiment-005-final-publication-evidence.md` when discussing the three remediated risks.

**Do not commit/push without explicit authorization.**

---

## Reproduction

```bash
export DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments
export PROVIDER_DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments_provider
.venv/bin/alembic upgrade head
.venv/bin/python -m provider.bootstrap
.venv/bin/pytest tests/test_experiment_005_*.py -q
.venv/bin/python -m experiments.experiment_005.corrected_runner \
  --repetitions 3 \
  --output-dir experiments/experiment_005/results/corrected
.venv/bin/pytest -q
```

**Engineering Beyond Assumptions** — Real systems. Reproducible failures. Measured trade-offs.
