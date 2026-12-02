# Experiment 005 — Final Publication Evidence

**Independent audit** by a Principal Distributed Systems / Payment / Reliability review.  
**Baseline SHA (pre-implementation):** `6e9b29cb8693bc1d93a5d21f4256b70a3b67c984`  
**Evidence set:** `experiments/experiment_005/results/` (matrix + scenarios)  
**Primary report reviewed:** `docs/experiment-005-technical-evidence-report.md`  
**Working tree at evidence capture:** dirty (Experiment 005 uncommitted)  
**Audit posture:** read-only code and evidence inspection; **no matrix rerun**; targeted quality-gate verification only.

> Fictional laboratory money only. No real payment processors or credentials.

---

## 1. Executive verdict

**GO WITH QUALIFICATIONS** for publication of Experiment 005.

The core research question is answered with preserved, independently inspectable evidence:

> When a provider commits a charge but the response is lost, blind retry and unsafe `NOT_FOUND` interpretation can create a second external charge; lookup-before-retry (immediate visibility) and conservative UNKNOWN + reconciliation avoided duplicates in the tested matrix. Exactly-once recovery cannot be guaranteed without stronger provider contracts.

Several original technical-report claims must be narrowed. The most important qualifications:

1. Matrix `provider_idempotent_control` performs **one** provider submission then reconciles — it does **not** demonstrate retry deduplication under provider idempotency.
2. Blind-retry / delayed-unsafe local duplicate observation during visibility delay uses laboratory `include_hidden` lookup; provider DB snapshots independently confirm two committed charges.
3. Reconciliation **short-circuits** on local `SUCCEEDED` before a fresh provider lookup, so late external duplicates after local success are not discovered by that path.
4. Local lease expiry on `SUBMITTING` can allow another submission claim; a lease is not knowledge of in-flight provider execution.
5. Exp005 payments do not write the Experiment 002 double-entry ledger; “balanced ledger” language must refer to local payment-operation consistency, not ledger settlement of provider charges.
6. Lost responses are application-level stalls past client timeout, not kernel network partitions.

---

## 2. Architecture verification

### 2.1 Database isolation

| Concern | Finding | Evidence |
| --- | --- | --- |
| Separate DBs | API uses `experiments`; provider uses `experiments_provider` | `compose.yaml`, `provider/settings.py`, `docker/postgres/init-provider-db.sql` |
| No cross-DB business queries | Transaction API talks to provider only via HTTPX | `app/payments/provider_client.py` |
| Provider ownership | Provider tables created by `provider.bootstrap`, not Alembic on API DB | `provider/bootstrap.py`, `provider/models.py` |
| Lab truncate guards | Destructive cleanup refuses non-lab hosts/DB names | `app/laboratory.py` (`experiments`, `experiments_provider`) |

### 2.2 HTTP service boundary

- Separate processes in matrix cells: distinct `api_pid` / `provider_pid` per JSON cell.
- Lifecycle: `experiments/experiment_005/lifecycle.py` starts `app.main:app` and `provider.main:app` on localhost ports.
- Provider endpoints: `POST /provider/charges`, `GET /provider/charges/{id}`, `GET /provider/charges/by-reference/{ref}`, `GET /provider/health`.

### 2.3 Payment state machine

Defined in `app/payments/states.py`:

`CREATED → SUBMITTING → SUCCEEDED | FAILED | UNKNOWN → RECONCILING → …` plus `MANUAL_REVIEW`.

`SUCCEEDED` and `FAILED` have empty outbound automated transition sets (terminal for those paths). `SUCCEEDED → UNKNOWN/FAILED` is rejected.

### 2.4 Idempotency contracts (independent)

| Contract | Mechanism | Guarantees |
| --- | --- | --- |
| Client → Transaction API | Unique `(scope, idempotency_key)` + fingerprint | Same key + payload → same local payment; conflict on payload mismatch |
| Transaction API → Provider | Optional `Idempotency-Key` only when strategy is `provider_idempotent` **and** provider enforce flag is on | Default provider mode is **non-idempotent**; same merchant reference may create multiple charges |

Merchant reference is stable per local payment (`new_merchant_reference` once in `create_or_get_payment`). Stability ≠ provider idempotency.

### 2.5 Transaction boundaries (no open local TX during HTTP)

`execute_payment` in `app/payments/service.py`:

1. Session: create intent → **commit**
2. Session: claim `SUBMITTING` → **commit**
3. **HTTP** `ProviderClient.create_charge` (no Session open)
4. Session: persist outcome → **commit**

Same pattern for `_blind_retry`, `_lookup_then_retry`, and `reconcile_payment` (claim/commit → HTTP lookup → apply/commit).

**Confirmed:** no local SQLAlchemy transaction remains open during the external provider call on these paths.

### 2.6 Persistent submission / reconciliation state

`PaymentOperation` stores status, `attempt_count`, `merchant_reference`, `provider_charge_id`, `next_reconciliation_at`, `reconciliation_attempts`, claim lease fields, version, events, and observed charges (`payment_observed_charges`).

### 2.7 Concurrency controls

- Unique constraints on local idempotency key and merchant reference.
- Submission claim lease (`claim_owner`, `claim_expires_at`, default 5s).
- Reconciliation claim with owner check; concurrent workers tested.
- Optimistic `version` increments on transitions (not a full CAS reject path for all writers).

**Risk (code):** if status is `SUBMITTING` and `claim_expires_at` has passed, `claim_for_submission` allows another owner to reclaim and continue. That lease expiry does **not** prove the original HTTP submission finished or failed. Unsafe if a caller then issues another `create_charge` while the first request is still in flight.

---

## 3. Blind retry evidence

### 3.1 Policy provenance

Matrix runner issues a **single** `POST /payments` with `recovery_strategy=blind_retry` and `fault_mode=lose_response`. It does not call the provider directly. Duplicate charges are produced inside `execute_payment` → `_blind_retry` (`app/payments/service.py`).

### 3.2 Cell-by-cell verification (all 3/3)

#### `blind_retry_lost_response-r1-86a971c4`

| Check | Value |
| --- | --- |
| JSON | `experiments/experiment_005/results/matrix/blind_retry_lost_response-r1.json` |
| Logical intentions | `1` (`logical_payment_intentions`) |
| Local payment ops | `1` (`local_snapshot.local_payment_operations`) |
| Payment ID | `0c40616d-29d6-4d80-90db-b5a6478e5c61` |
| Merchant reference | `pay-efadf54e-955b-46bb-9127-938511cb265e` |
| Idempotency key | `e5-blind_retry_lost_response-r1-86a971c4` |
| Attempt count | `2` |
| Provider charge IDs | `0d6b0313-…` (fault `lose_response`, created `02:54:04.724796Z`) then `ff6857a4-…` (fault `normal`, created `02:54:04.887872Z`) |
| Same reference / payload | Yes — one ref; both `1000 USD` |
| Unintended extras | `duplicate_external_charges=1` |
| Final local state | `MANUAL_REVIEW` |
| Event sequence | `intent_created` → `claimed_for_submission` → `provider_unknown` (`timeout`) → `claimed_for_submission` (`blind-9ebf6c`) |

Lost response mechanism: provider commits then sleeps past client timeout (`provider/main.py` transport `lose_response`; client timeout 0.15s). First charge `fault_mode=lose_response`; second `normal` (retry clears lose-response fault).

#### r2 / r3 (same pattern)

| Rep | Run ID | Payment ID | Charge IDs | Final |
| --- | --- | --- | --- | --- |
| 2 | `…-c599bea8` | `4101f280-…` | `36435940-…`, `0dc122fd-…` | `MANUAL_REVIEW` |
| 3 | `…-5362f08a` | `de0179e7-…` | `0a4c75d5-…`, `95fd13e7-…` | `MANUAL_REVIEW` |

All three: intentions=1, local ops=1, provider requests=2, committed=2, duplicates=1, same merchant reference, matching `1000 USD`.

**Verdict:** Duplicate external charge reproduction is **SUPPORTED** and caused by the recovery policy, not test-only provider calls.

---

## 4. Delayed visibility evidence

### 4.1 Unsafe path (`lookup_then_retry` + `lose_response_delayed_visibility`)

Example r1 (`delayed_visibility_unsafe-r1-c6de36af`):

| Instant | Observation |
| --- | --- |
| `02:54:12.685492Z` | First charge committed (`21b85b37-…`, fault `lose_response_delayed_visibility`) |
| `02:54:13.074916Z` | First charge `visible_at` (**≈389 ms** after create; configured delay 400 ms) |
| `02:54:12.828126Z` | Local `provider_unknown` / timeout — response lost after commit |
| `02:54:12.850452Z` | `lookup_empty` event — production-like reference lookup returned no visible charges |
| `02:54:12.852624Z` | Blind resubmit claim (`blind-b4abb7`) |
| `02:54:12.860064Z` | Second charge committed (`a41bc9bc-…`, fault `normal`, immediately visible) |

Distinction:

- **Real provider state at lookup:** first charge already durable in `experiments_provider`.
- **Lookup visibility:** filtered by `visible_at` in `provider.service.list_by_reference` unless `include_hidden`.
- Unsafe strategy treated empty lookup as permission to charge again → second independent commit.
- Local audit observed both charges via `source=blind_retry_audit` while `EXPERIMENT_005_LAB` enables `include_hidden` on that audit lookup. **Provider snapshot** (DB inspection) independently shows two committed IDs — the financial duplicate is real; mid-delay local observation used a laboratory visibility override.

All 3 unsafe reps: charges=2, duplicates=1, `MANUAL_REVIEW`, events include `lookup_empty`.

### 4.2 Conservative path

Example r1 (`delayed_visibility_conservative-r1-38276283`):

- Initial status `UNKNOWN` after timeout; `attempt_count=1`.
- Runner waits configured `wait_visibility_ms=450` then reconciles once.
- Events: `provider_unknown` → `reconcile_claimed` → `provider_success`.
- Provider charges=1; duplicates=0; final `SUCCEEDED`.
- Charge `1414d484-…`: created `02:54:16.617187Z`, visible `02:54:17.006595Z` (≈389 ms).
- UNKNOWN duration (event delta): ≈0.47 s (`provider_unknown` 16.759539Z → `provider_success` 17.257045Z).

Matrix cells do **not** record an early in-run `keep_unknown_not_found` (they wait past visibility). Early NOT_FOUND conservative behavior is evidenced by integration test `test_delayed_visibility_not_found_is_not_nonexecution` (assert `keep_unknown_not_found`, then later `resolved_success`).

**Verdict:** Delayed visibility narrative is **SUPPORTED**, with the lab/`include_hidden` qualification for mid-delay local dual observation on the unsafe path.

---

## 5. UNKNOWN and reconciliation safety

| Topic | Assessment |
| --- | --- |
| UNKNOWN persistence | Durable DB status + `provider_unknown` events; client replay of UNKNOWN does not auto-resubmit (`execute_payment` early return) |
| Recovery scheduling | `next_reconciliation_at` + backoff settings; lab/on-demand reconcile endpoints |
| Retry budgets | `payment_reconcile_max_attempts`; escalation to `MANUAL_REVIEW` when exhausted / provider unavailable (test-backed) |
| Worker claiming | `claim_for_reconciliation` with owner/lease |
| Lease expiry | Submission reclaim after expiry is possible for `SUBMITTING`; **unsafe if coupled to another charge** while original HTTP in flight |
| Concurrent reconciliation | `test_concurrent_reconciliation_workers` → single `SUCCEEDED` |
| Stale worker protection | Claim owner check after lookup; terminal `SUCCEEDED` rejects further transition |
| Terminal protection | `ALLOWED_TRANSITIONS[SUCCEEDED]=∅`; `apply_provider_success` no-ops if already succeeded |
| Crash recovery | Integration test crashes after provider commit, forces UNKNOWN from SUBMITTING, reconciles — **not** a full OS process restart matrix cell |
| Manual escalation | Provider-unavailable test → `MANUAL_REVIEW`; duplicate charges → `MANUAL_REVIEW` |

**Restart erase risk:** Ambiguous outcomes persisted as UNKNOWN survive API process stop/start in design and crash-boundary test. Matrix does not itself restart mid-UNKNOWN; evidence is **SUPPORTED WITH QUALIFICATIONS** (test-level, not matrix crash orchestration).

**Lease ≠ provider knowledge:** **SUPPORTED** as a remaining engineering risk.

---

## 6. Duplicate detection audit

### How duplicates are discovered

1. After unsafe resubmit, `_blind_retry` looks up by merchant reference and records all returned charges into `payment_observed_charges`.
2. If count > 1 → transition `MANUAL_REVIEW` with `multiple_provider_charges`.
3. Matrix financial check also compares provider DB snapshot vs local intentions (`financial_invariant_violations`).

### After delayed visibility

- Unsafe matrix cells detect two charges in local audit (lab include_hidden at observation time) **and** in provider snapshots.
- Conservative cells never create a second charge; reconciliation sees one visible charge after wait.

### After local success

`reconcile_payment` returns `already_succeeded` **without performing a provider lookup** when status is already `SUCCEEDED` (`app/payments/reconciliation.py` lines 101–110).

**Implication:** if a second provider charge appeared after local success, automatic reconciliation would not record it. Terminal-state protection prevents flipping `SUCCEEDED` back to UNKNOWN, but also blocks this reconcile path from attaching late discrepancy observations.

**Laboratory vs production-like truth:** Provider DB / privileged inspection can still see discrepancies; the automated reconcile path after success does not. Claim that “a locally successful operation must not make later external discrepancies invisible to the audit” is only partially met — audit tables + lab metrics can show history of observed charges, but **post-success reconcile will not refresh** provider state.

---

## 7. Provider idempotency comparison

### Matrix cells (insufficient for retry-dedup claim)

All three `provider_idempotent_control` cells:

- `provider_charge_requests=1`, `attempt_count=1`
- Flow: lose_response → UNKNOWN → reconcile → SUCCEEDED
- `provider_enforce_idempotency=true`, strategy sends Idempotency-Key on the **single** submission
- Description text claims “prevents duplicate on retry path” — **overstated relative to measured path**

No second submission attempt exists in these cells to exercise provider replay.

### What *is* evidenced elsewhere

- Unit/integration: `tests/test_experiment_005_provider.py::test_provider_idempotent_mode` — two POSTs, same key/payload, same charge ID, `idempotent_replay=true`.
- Conflict/concurrent provider behavior: separate provider tests exist for non-idempotent concurrency and conflict plumbing in provider service code.

**Classification for matrix publication claim of retry deduplication:** **INCONCLUSIVE / insufficiently exercised.**  
**Classification for “provider can enforce idempotency in the simulator”:** **SUPPORTED** (provider tests), not by the matrix recovery comparison as run.

---

## 8. Complete results table (15 matrix cells)

Configured client timeout: **150 ms**. Configured visibility delay (delayed cells): **400 ms**. Measured submit latency includes timeout stall (~195–245 ms) — **not** a throughput metric.

| Run ID | Scenario | Strategy | Intentions | Prov req | Prov committed | Dups | Status lookups (runner) | Final local | Recon attempts | Manual | Fin. violations |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `blind_retry_lost_response-r1-86a971c4` | blind_retry_lost_response | blind_retry | 1 | 2 | 2 | 1 | 0* | MANUAL_REVIEW | 0 | 1 | yes |
| `…-r2-c599bea8` | same | blind_retry | 1 | 2 | 2 | 1 | 0* | MANUAL_REVIEW | 0 | 1 | yes |
| `…-r3-5362f08a` | same | blind_retry | 1 | 2 | 2 | 1 | 0* | MANUAL_REVIEW | 0 | 1 | yes |
| `lookup_before_retry-r1-f98b0f01` | lookup_before_retry | lookup_then_retry | 1 | 1 | 1 | 0 | 0* | SUCCEEDED | 0 | 0 | no |
| `…-r2-d4d822ee` | same | lookup_then_retry | 1 | 1 | 1 | 0 | 0* | SUCCEEDED | 0 | 0 | no |
| `…-r3-882cc8aa` | same | lookup_then_retry | 1 | 1 | 1 | 0 | 0* | SUCCEEDED | 0 | 0 | no |
| `delayed_visibility_unsafe-r1-c6de36af` | delayed_visibility_unsafe | lookup_then_retry | 1 | 2 | 2 | 1 | 0* | MANUAL_REVIEW | 0 | 1 | yes |
| `…-r2-e4a33cde` | same | lookup_then_retry | 1 | 2 | 2 | 1 | 0* | MANUAL_REVIEW | 0 | 1 | yes |
| `…-r3-b7791946` | same | lookup_then_retry | 1 | 2 | 2 | 1 | 0* | MANUAL_REVIEW | 0 | 1 | yes |
| `delayed_visibility_conservative-r1-38276283` | delayed_visibility_conservative | conservative | 1 | 1 | 1 | 0 | 1 | SUCCEEDED | 1 | 0 | no |
| `…-r2-b30a794c` | same | conservative | 1 | 1 | 1 | 0 | 1 | SUCCEEDED | 1 | 0 | no |
| `…-r3-2b96e7c4` | same | conservative | 1 | 1 | 1 | 0 | 1 | SUCCEEDED | 1 | 0 | no |
| `provider_idempotent_control-r1-e4444b18` | provider_idempotent_control | provider_idempotent | 1 | 1 | 1 | 0 | 1 | SUCCEEDED | 1 | 0 | no |
| `…-r2-0ce65e36` | same | provider_idempotent | 1 | 1 | 1 | 0 | 1 | SUCCEEDED | 1 | 0 | no |
| `…-r3-65981662` | same | provider_idempotent | 1 | 1 | 1 | 0 | 1 | SUCCEEDED | 1 | 0 | no |

\*Runner `status_lookups` counts only explicit `/reconcile` polls. In-process lookups (lookup-before-retry / blind-retry audit) are **undercounted** in JSON; audit events (`lookup_empty`, observed charges from lookup) prove they occurred.

Client timeouts: not a separate counter field; evidenced by `provider_unknown` detail `timeout` and submit latency > 150 ms on lose-response cells. `client_retries` field is 0 in all cells (no HTTP client retry loop in runner).

---

## 9. Actual recovery metrics

### Aggregates by scenario (n=3 each)

| Scenario | Prov committed (min–max) | Dups (min–max) | Submit latency ms (min–max; median) | Recon latency ms (when present) | UNKNOWN→terminal (event-based) |
| --- | --- | --- | --- | --- | --- |
| Blind retry | 2–2 | 1–1 | 225.6–228.4; **226.5** | n/a | Resolves inside submit to MANUAL_REVIEW (~0.16–0.17 s from unknown event to second claim) |
| Lookup before retry | 1–1 | 0–0 | 215.3–218.6; **216.3** | n/a | Terminal SUCCEEDED inside submit |
| Delayed unsafe | 2–2 | 1–1 | 233.5–245.0; **240.2** | n/a | lookup_empty then second charge |
| Delayed conservative | 1–1 | 0–0 | 195.5–202.2; **197.8** | 32.6–39.5 (n=1/cell) | ≈0.47–0.50 s UNKNOWN (includes configured 450 ms wait) |
| Provider idempotent control | 1–1 | 0–0 | 195.4–199.2; **196.0** | 24.9–26.5 (n=1/cell) | UNKNOWN then one reconcile |

**Do not publish p99** from these single-payment cells. Recorded p99 equals p50 when `count=1` and is labeled `p99_unstable_small_sample` in JSON.

**Configured vs measured:** visibility delay configured 400 ms; measured create→visible ≈389 ms on sampled delayed charges. Client timeout configured 150 ms; lose-response submit latencies ≈195–245 ms.

---

## 10. Publication claim classifications

| # | Statement | Classification | Strongest counterevidence / limit |
| --- | --- | --- | --- |
| 1 | Local idempotency does not guarantee one external charge | **SUPPORTED** | Blind-retry + delayed-unsafe matrix: 1 local op, 2 provider charges |
| 2 | Blind retry after lost response can duplicate a charge | **SUPPORTED** | 3/3 cells; policy-driven second `create_charge` |
| 3 | A balanced local ledger can coexist with duplicate external effects | **SUPPORTED WITH QUALIFICATIONS** | Local payment uniqueness holds; Exp002 ledger is not written by Exp005 payments — do not claim double-entry settlement of provider charges |
| 4 | Lookup-before-retry avoids duplication when status is immediately visible | **SUPPORTED** | 3/3: 1 charge, SUCCEEDED; events show unknown then success without second charge |
| 5 | NOT_FOUND under eventual consistency may conceal a committed charge | **SUPPORTED** | `lookup_empty` while first charge already committed; visible_at in future |
| 6 | Conservative reconciliation avoids unsafe resubmission in tested scenarios | **SUPPORTED** | 3/3 delayed conservative: 1 charge; tests show early keep_unknown |
| 7 | UNKNOWN recovery survives application restarts | **SUPPORTED WITH QUALIFICATIONS** | Durable UNKNOWN + crash-boundary test; no matrix full-process restart cell |
| 8 | Concurrent reconciliation does not silently overwrite terminal outcomes | **SUPPORTED WITH QUALIFICATIONS** | Barrier test → one SUCCEEDED; sample is laboratory concurrency, not production load |
| 9 | Provider-side idempotency deduplicates repeated charge requests | **INCONCLUSIVE** (matrix) / **SUPPORTED** (provider unit test only) | Matrix: single submission; unit test: two POSTs same key |
| 10 | Reconciliation detects external duplicates independently of local ledger checks | **SUPPORTED WITH QUALIFICATIONS** | Detects while non-terminal / via blind-retry audit + provider snapshot; **not** after SUCCEEDED short-circuit |
| 11 | Payment recovery can be guaranteed without authoritative provider semantics | **NOT SUPPORTED** | ADR and delayed-visibility results show residual ambiguity; escalation required |
| 12 | Simulator demonstrates general commercial gateway behavior | **NOT SUPPORTED** | Fictional non-idempotent provider; app-level lost-response simulation |

---

## 11. Remaining engineering risks

1. **In-flight submission vs expired lease** — reclaiming `SUBMITTING` after lease expiry can authorize another external charge.
2. **Post-success blindness** — reconcile skips lookup once local status is `SUCCEEDED`.
3. **Visibility vs truth** — empty reference lookup ≠ non-execution under delayed visibility / async processing.
4. **Lab include_hidden** — must not be treated as a production status API.
5. **Metric undercount** — runner `status_lookups` / missing explicit timeout counters can mislead if quoted without audit events.
6. **No provider-idempotent retry cell** in the comparison matrix.
7. **Application-level partition** — not equivalent to real network failure testing.
8. **Payments vs ledger** — external charge discrepancies are not automatically projected into Exp002 ledger entries.

---

## 12. Exact numbers safe to publish

Safe to state (this evidence set, n=3 per cell unless noted):

- Blind retry after lost response: **2** provider charges, **1** duplicate, local **MANUAL_REVIEW**, **1** local payment intention — **3/3**.
- Lookup-before-retry (immediate visibility): **1** provider charge, **0** duplicates, local **SUCCEEDED** — **3/3**.
- Delayed visibility + unsafe NOT_FOUND retry: **2** charges, **1** duplicate, **MANUAL_REVIEW** — **3/3**.
- Delayed visibility + conservative reconcile: **1** charge, **0** duplicates, **SUCCEEDED** — **3/3**.
- Configured client timeout **150 ms**; configured visibility delay **400 ms** on delayed cells.
- Quality gates: ruff pass, mypy pass, Alembic head **004**, full suite **89 passed** (two prior runs), Exp005-focused **27 passed** (re-verified this audit).
- PostgreSQL **17.11**, Python **3.13.11** (from evidence/report).

**Do not publish as proven:**

- Provider-idempotent matrix “retry deduplication”.
- p99 recovery latency from single-payment cells.
- Generalization to Stripe/Adyen/PayPal.
- Exactly-once recovery without authoritative provider semantics.
- Equivalence of app-level response stall to network partition testing.
- “Balanced Exp002 ledger” for provider charges.

---

## 13. Quality gates (audit verification)

| Gate | Reported | Independently verified this audit |
| --- | --- | --- |
| Ruff | pass | pass (`app provider experiments tests alembic`) |
| Mypy | pass | pass (same scopes) |
| Alembic | `004` current/head | `004 (head)` |
| Full pytest ×2 | 89 passed | Prior run logs `/tmp/pytest-e5-r{1,2}.txt` show 89; **not re-run** in full this audit |
| Exp005-focused | 27 | **27 passed** re-run (`tests/test_experiment_005_*.py`) |

No destructive DB resets beyond what those targeted tests perform under laboratory URL guards.

---

## 14. Reproduction commands

```bash
docker compose up -d db
export DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments
export PROVIDER_DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments_provider
.venv/bin/alembic upgrade head
.venv/bin/python -m provider.bootstrap
.venv/bin/python -m experiments.experiment_005.runner --matrix --repetitions 3 \
  --output-dir experiments/experiment_005/results
.venv/bin/python -m experiments.experiment_005.analysis \
  experiments/experiment_005/results/matrix
.venv/bin/pytest -q
.venv/bin/pytest tests/test_experiment_005_*.py -q
```

Evidence paths:

- Matrix JSON: `experiments/experiment_005/results/matrix/*-r*.json`
- Analysis: `experiments/experiment_005/results/matrix/analysis.json`
- ADR: `docs/adr/0006-external-provider-uncertainty-and-reconciliation.md`
- Prior report: `docs/experiment-005-technical-evidence-report.md`

---

## 15. Final GO / NO-GO assessment

### GO WITH QUALIFICATIONS

Publish Experiment 005 if public claims stay within §10–§12.

**Ship these conclusions:**

1. Local idempotency does not imply one external charge.
2. Blind retry after a lost post-commit response duplicated charges under the unsafe strategy (3/3).
3. Immediate-visibility lookup-before-retry recovered without a second charge (3/3).
4. Delayed visibility makes `NOT_FOUND` unsafe as proof of non-execution (3/3 unsafe duplicates; 3/3 conservative single charge).
5. Residual uncertainty remains when the provider lacks idempotency and authoritative absence semantics.

**Hold or qualify these:**

1. Provider-idempotent matrix as a retry-dedup comparison.
2. Post-success automatic duplicate discovery via reconciliation.
3. Commercial gateway generalization.
4. p99 / high-percentile recovery latency.
5. Exp002 ledger balance as proof about provider-side effects.

**Engineering Beyond Assumptions** — Real systems. Reproducible failures. Measured trade-offs.
