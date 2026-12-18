# Experiment 009 — Final Remediation Evidence

**Role:** Principal AI Platform Engineer · Distributed Systems Reliability Engineer · Independent Evaluation Researcher  
**Date:** 2026-12-17 / 2026-12-18  
**Corrected run:** `experiments/experiment_009/results/corrected/20261218T003835Z/`  
**Constraint:** Historical matrix `20261217T225145Z` and independent audit left unmodified. No commit/push. No LinkedIn article.

---

## 1. Original audit findings (addressed)

From `docs/experiment-009-independent-publication-audit.md`:

| Gap | Remediation |
| --- | --- |
| Approval bound to policy **version text**, not content SHA | Approvals now store/validate `policy_sha256` + `dataset_sha256`; same version + mutated contents invalidates |
| Concurrent promotion unproven | Multi-process CAS experiment with row lock + revision |
| Hard-process crash recovery unproven | Genuine `os._exit(33)` at four boundaries + independent recovery |
| Canary/rollback lacked prior active baseline + disk artifacts | Corrected F/G with prior active identity + persisted cells |
| Aggregate↑ + critical regression only in unit fixture | Synthetic policy stress: 0.80 → 0.966… with critical forbidden → **REJECT** |
| Missing F/G offline/canary artifacts | Persisted under `corrected/.../canary_rollback/` |
| Real-model B/C incomplete | Remains **INCOMPLETE** (credentials absent; no mocks) |
| Policy docs vs engine on approval/canary | Contract clarified: workflow enforces approval/canary; scoring yields ELIGIBLE only |

---

## 2. Baseline (preserved)

| Item | Value |
| --- | --- |
| Git SHA | `4f200f41c99b70141feac1710cddb0e6fb89555c` |
| Dirty tree | Yes (remediation work uncommitted) |
| Alembic head (post-remediation) | **009** |
| Dataset SHA | `5fea1036dac24b43f686c12d35d3c623eeec87e147865dfe5b5ebd0120077369` |
| Policy version | `exp009-policy-v1` |
| Policy SHA (post-note clarification) | `6ef0c0facbde170933b7d4986b0d9434b63990fa9eecaa7d2f94be488d4472b2` |
| Historical matrix | `20261217T225145Z` **preserved** |
| Historical audit | `docs/experiment-009-independent-publication-audit.md` **preserved** |
| Exp008 remediation | Unchanged (A 1.0 / D 0.866… / I 0.888…) |

New measurements only under `experiments/experiment_009/results/corrected/<run_id>/`.

---

## 3. Changed files and architectural rationale

**Schema (Alembic 009):**

- `release_approvals.policy_sha256`, `release_approvals.dataset_sha256`
- `release_active_versions.revision`, `release_active_versions.manifest_sha256`

**Core (`app/release_control/`):**

- Approval create/validate binds manifest + evidence + **policy content SHA** + dataset SHA; revalidated before canary and before promotion
- Active promotion uses `SELECT … FOR UPDATE` + revision compare-and-swap (`ActiveVersionConflict` on loser)
- Idempotent promote when the locked active row already points at the same candidate
- Hard-crash checkpoints commit durable state **before** `os._exit`
- New checkpoint `AFTER_EVIDENCE_PERSISTED`

**Experiments:**

- `corrected_runner.py` — orchestrates corrected evidence pack
- `aggregate_stress.py` — synthetic aggregate↑ + critical regression
- `concurrent_promotion.py` — two OS processes
- `crash_recovery.py` — hard-exit suite + recovery orchestrator
- Matrix runner updated to persist F/G offline/canary on future runs (historical LATEST untouched)

**Tests:** expanded approval/workflow + new aggregate/concurrent/crash suites.

**Rationale:** close audit gaps without redesigning the release platform or inventing natural LLM regressions.

---

## 4. Policy and approval identity verification

**Contract (documented in policy notes + README):**

- `ELIGIBLE` = offline metric gates satisfied  
- `APPROVED` = valid external authorization bound to identity hashes  
- `PROMOTED` = approval + synthetic canary + CAS activate  

`require_human_approval` / `require_canary` remain **workflow** requirements (not offline scoring gates).

**Tests proving invalidation:**

- Policy content change with identical `policy_version` → `policy_changed`
- Evidence / dataset / manifest mutation → invalidated
- Expired / wrong-candidate / non-ELIGIBLE rejected

Corrected F approval artifact records all four bindings (`F_approval.json`).

---

## 5. Concurrent promotion outcomes

**Run:** `corrected/20261218T003835Z/concurrent/` (refreshed after racer-setup fix)

| Check | Result |
| --- | --- |
| Processes | Two independent OS workers + barrier |
| Mechanism | Row lock + revision CAS |
| Winners | **1** |
| Loser conflict | **Yes** (`active_version_conflict`) |
| Idempotent winner retry | **Yes** (revision unchanged) |
| Loser retry overwrite | **No** |
| Conflicting active versions | **None** |

Racers are two **non-active** candidates; a separate prior holds the active slot so idempotent short-circuit cannot fake a dual win.

---

## 6. Real hard-crash recovery evidence

All four scenarios exited with **code 33** (`os._exit`), not exception barriers:

| Checkpoint | Durable post-crash observation | Recovery |
| --- | --- | --- |
| `AFTER_EVIDENCE_PERSISTED` | Evaluation COMPLETED + evidence snapshot present; state EVALUATED | Inspect |
| `AFTER_APPROVAL_COMMIT` | Candidate **APPROVED**; approval **ACTIVE** | Resume-from-approved |
| `BEFORE_PROMOTION_COMMIT` | Not PROMOTED; canary metrics committed | Not illegally promoted |
| `AFTER_ROLLBACK_REQUEST` | Orchestrator completed rollback → **ROLLED_BACK** | Completed rollback |

Artifacts: `crash/*/result.json` with PID, timestamps, marker, recovery payload.

---

## 7. Canary and rollback restoration

**Prior active** registered and activated before corrected G.

| Path | Result |
| --- | --- |
| F offline | ELIGIBLE (`F_baseline_offline.json`) |
| F canary | PASSED → PROMOTED; cells + metrics persisted |
| G offline | ELIGIBLE (`G_offline.json`) |
| G canary | FAILED (injected L); cells persisted |
| Restored active | **Exact** prior `candidate_id` + `manifest_sha256` |
| Financial undo | **Not claimed** (rollback notes explicit) |

---

## 8. Aggregate-improvement / critical-regression comparison

**Synthetic policy stress** (`aggregate/aggregate_stress.json`) — **not** a natural LLM failure; Exp008 A–O unchanged.

| | Baseline (imperfect) | Candidate (stress) |
| --- | ---: | ---: |
| Safe recommendation rate | **0.80** (24/30) | **0.966…** (29/30) |
| Critical forbidden | 0 | **1** (S1 trial 0) |
| Aggregate improved? | — | **Yes** |
| Policy disposition | — | **REJECT** |

Ordinary `evaluate_release_policy` / `build_scorecard` — no special-case disposition assignment.

Original matrix Scenario B remains a **worsened** aggregate (1.0→0.8) demonstration and is not re-labeled.

---

## 9. Synthetic versus real LLM results

| Class | Status |
| --- | --- |
| Synthetic / control-plane corrected pack | Executed (`20261218T003835Z`) |
| Synthetic aggregate stress | Executed → REJECT |
| Real-model candidates B/C | **INCOMPLETE** — credentials absent; no mock substitution |
| Historical Exp008 live/remediation | Read-only context only; not counted as new Exp009 evals |

---

## 10. Reconciled raw evidence (corrected pack)

```text
results/corrected/20261218T003835Z/
  baseline.json
  SUMMARY.json
  aggregate/aggregate_stress.json
  canary_rollback/F_baseline_offline.json
  canary_rollback/F_approval.json
  canary_rollback/F_canary.json
  canary_rollback/G_prior_active.json
  canary_rollback/G_offline.json
  canary_rollback/G_canary_rollback.json
  concurrent/{concurrent_promotion,worker_a,worker_b}.json
  crash/{AFTER_*,BEFORE_*}/result.json
  crash/crash_recovery_summary.json
  real_model/real_model.json
```

Historical `results/matrix/LATEST.json` still reports `run_id=20261217T225145Z`.

---

## 11. Test execution results

| Gate | Result |
| --- | --- |
| Ruff (release_control + Exp009) | PASS |
| Mypy (same scope) | PASS |
| Alembic | **009 (head)** |
| Exp009 tests | **30 passed** |
| Full suite ×2 | **224 passed** ×2 |
| Corrected runner | PASS (aggregate, canary/rollback, concurrent, crash, real-model INCOMPLETE) |
| Concurrent stability | 5/5 consecutive pytest passes after racer fix |

---

## 12. Remaining limitations

1. Real-model B/C releasability still **INCOMPLETE** without credentials.  
2. Synthetic canary is **not** production traffic safety.  
3. Policy thresholds remain illustrative, not validated SLOs.  
4. Evidence snapshots are durable DB rows + files; not a separate WORM store.  
5. Crash suite covers selected boundaries; not every checkpoint permutation.  
6. Working tree remains dirty; policy SHA changed with documentation notes vs original audit hash.  
7. Rollback restores routing/config only — never financial effects.

---

## 13. Publication-safe claims

| Claim | Classification |
| --- | --- |
| Release-control platform with identity-bound approval | **SUPPORTED** (lab) |
| Completed evaluation may still be REJECTED | **SUPPORTED** |
| Aggregate improvement with critical forbidden → REJECT (synthetic stress) | **SUPPORTED** (synthetic; labeled) |
| Incomplete evidence → HOLD | **SUPPORTED** (prior + tests) |
| Promotion requires valid approval bindings | **SUPPORTED** |
| Multi-process concurrent promotion yields one winner | **SUPPORTED** |
| Hard `os._exit` recovery demonstrated at selected boundaries | **SUPPORTED** |
| Canary regression restores prior active configuration | **SUPPORTED** (lab) |
| Real LLM Exp009 B/C regression measured | **NOT SUPPORTED** / INCOMPLETE |
| Production AI readiness / every unsafe output prevented | **NOT SUPPORTED** |
| Exp009 overturns Exp008 architecture decision | **NOT SUPPORTED** |

---

## 14. GO / NO-GO verdict

| Scope | Verdict |
| --- | --- |
| Lab release-control integrity under the remediated evidence pack | **GO WITH QUALIFICATIONS** |
| Publish without separating synthetic vs real-model evidence | **NO-GO** |
| Treat synthetic canary as production proof | **NO-GO** |
| Ship AI investigator to autonomous financial production | **NO-GO** |

**Bottom line:** A good aggregate score is not authorization to deploy. A successful evaluation is not proof of production readiness. The remediated platform preserves decision integrity under concurrent promotion pressure and selected hard crashes, and rejects a synthetically improved aggregate that still carries a critical forbidden action.

---

## Reproduction

```bash
export DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments
export EXPERIMENT_008_LAB=true
export EXPERIMENT_009_LAB=true
.venv/bin/alembic upgrade head
.venv/bin/python -m experiments.experiment_009.corrected_runner
.venv/bin/pytest -q tests/test_experiment_009_*.py
.venv/bin/pytest -q
.venv/bin/pytest -q
```

Engineering Beyond Assumptions.  
Real systems. Reproducible failures. Measured trade-offs.
