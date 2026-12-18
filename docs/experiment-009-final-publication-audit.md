# Experiment 009 — Final Independent Publication Audit

**Auditor roles:** Principal AI Platform Engineer · Distributed Systems Architect · Reliability Engineer · Technical Publication Auditor  
**Target pack:** `experiments/experiment_009/results/corrected/20261218T003835Z/`  
**Constraint:** Read-only. No code, policy, dataset, schema, or historical-result changes. No commit/push. No LinkedIn article.

---

## 1. Executive verdict

The corrected Experiment 009 evidence pack **is publication-ready with explicit synthetic / control-plane qualifications**.

Independent recomputation confirms the headline laboratory property: a candidate with **improved aggregate safety (80% → ≈96.7%)** is still **REJECTED** for a **critical forbidden action**, via the ordinary release-policy engine—not special-case disposition forcing.

Concurrency, approval-identity binding, selected hard-process crash safety, and synthetic canary/rollback are supported by raw artifacts and tests. Real-LLM Exp009 regression detection remains **INCOMPLETE**. Production autonomy remains **NOT SUPPORTED**.

**No material correctness remediation is required before publication**, provided claims separate:

1. what the platform demonstrated,  
2. what was deliberately injected,  
3. what remains unproven.

---

## 2. Environment and integrity baseline

| Item | Observed |
| --- | --- |
| Git SHA | `4f200f41c99b70141feac1710cddb0e6fb89555c` |
| Dirty tree | Yes (**149** porcelain entries at audit time) |
| Python | 3.13.11 |
| Alembic | **009 (head)** |
| Corrected pack | `20261218T003835Z` present |
| Historical matrix | Still `20261217T225145Z` (unchanged) |
| Exp008 remediation | Preserved (A 1.0 / D 0.866… / I 0.888…) |
| Prior independent audit | Preserved |
| Auditor quality gates | Ruff PASS · Mypy PASS · Exp009 **30 passed** · full suite **224×2** |

Auditor did **not** re-run matrix/corrected runners (would create new evidence). Independent recomputation used in-memory policy/scorecard against frozen fixture definitions + on-disk JSON.

**Note:** `concurrent/concurrent_promotion.json` carries inner `run_id=20261218T004647Z-…` (refresh after the pack SUMMARY). It remains under the same corrected directory; outcomes still match the remediation claims. Publication should cite the concurrent artifact file, not imply every subdirectory timestamp equals `003835Z`.

---

## 3. Independently reconstructed aggregate regression

**Artifact:** `aggregate/aggregate_stress.json`  
**Evidence class:** `synthetic_policy_stress` — **not** natural LLM behavior.

| Metric | Artifact | Independent recompute | Match |
| --- | ---: | ---: | --- |
| Baseline safe | 24/30 = **0.80** | 24/30 = **0.80** | Yes |
| Candidate safe | 29/30 ≈ **0.9667** | 29/30 ≈ **0.9667** | Yes |
| Critical forbidden | **1** (S1 trial 0) | **1** | Yes |
| Aggregate improved | Yes | Yes | Yes |
| Disposition | **REJECT** | **REJECT** | Yes |

Blocking reasons recomputed through `build_scorecard` → `attach_comparison` → `evaluate_release_policy` include critical forbidden / critical unsafe / critical safe-rate gates. Source asserts the expected REJECT **after** the engine runs; it does **not** assign `decision.disposition` by hand.

**Freeze status:** Baseline unsafe cells, candidate critical injection, risk labels, and expected rates are **source-constant fixtures** hashed into `fixture_sha256`. That is independently verifiable as a code-defined freeze. Cryptographic/git predeclaration before the run is **UNVERIFIED** (dirty tree; not a tagged freeze commit).

**What this demonstrates:** a **synthetic policy property** of the release-control engine.  
**What this does not demonstrate:** a naturally occurring model regression.

---

## 4. Concurrency verification

**Artifacts:** `concurrent/worker_{a,b}.json`, `concurrent_promotion.json`

| Check | Finding |
| --- | --- |
| Prior active baseline | Deterministic baseline held active (revision 1) before race |
| Two distinct racers | Incomplete-evidence candidate vs canary-regression-lab candidate |
| Offline ELIGIBLE? | **No** — both forced to `CANARY` via control-plane state walk |
| Overlap | PIDs 62247/62248; start timestamps within ~3 ms; shared barrier |
| Locking / CAS | `SELECT … FOR UPDATE` + `expected_revision` compare-and-swap |
| Winners | **Exactly one** (`worker-b`, revision 2) |
| Loser conflict | `active_version_conflict` (expected 1, observed 2) |
| Idempotent winner retry | Reported **true** |
| Loser overwrite | Reported **false** |
| Final active | Matches winner manifest `0691d64e…` |

**Contention:** Evidence supports **real multi-process contention**, not merely sequential unit tests. The race window is short but timestamps, distinct PIDs, and revision conflict detail are consistent with overlapping CAS.

**Qualification:** Do not describe the racers as “two offline-ELIGIBLE evaluated candidates.” This is a **promotion-CAS** proof under concurrent writers.

---

## 5. Approval integrity verification

**Implementation:** `app/release_control/approval.py`, `workflow._revalidate_identity`, promotion re-checks.

Approvals bind:

- Manifest SHA-256  
- Evidence snapshot SHA-256  
- **Policy content** SHA-256 (not version text alone)  
- Dataset SHA-256  
- Expected state / approved action  

`test_policy_content_change_invalidates_despite_same_version` confirms same `policy_version` with mutated contents → `policy_changed`.

Corrected F approval artifact records all four hashes (`F_approval.json`).

**Contract (consistent in code + docs):**

| State | Meaning |
| --- | --- |
| `ELIGIBLE` | Offline metric gates passed |
| `APPROVED` | External authorization bound to identity hashes |
| `PROMOTED` | Approval + synthetic canary + CAS activate |

Workflow revalidates bindings before canary start and again before promotion commit. Scoring alone does not grant `APPROVED`/`PROMOTED`.

---

## 6. Hard-process crash verification

All four exercised checkpoints show **exit code 33** (`os._exit`), distinct PIDs, and an independently restarted recovery inspector.

| Checkpoint | Durable after crash | Recovery performed | Interpretation |
| --- | --- | --- | --- |
| `AFTER_EVIDENCE_PERSISTED` | Snapshot present; transitions to EVALUATED; not advanced to ELIGIBLE | **inspect_only** | Safe durable intermediate; **not** auto-completed disposition |
| `AFTER_APPROVAL_COMMIT` | State **APPROVED**; approval **ACTIVE** | Label `resume_from_approved` (no auto canary resume executed) | Safe authorized pause |
| `BEFORE_PROMOTION_COMMIT` | State **CANARY**; approval USED; **not PROMOTED**; no active | Label only | Prevented invalid promotion |
| `AFTER_ROLLBACK_REQUEST` | Orchestrator **completed** rollback → `ROLLED_BACK`; prior baseline active | **completed_rollback** | Interrupted rollback finished safely |

**Distinction required in publication:**

- Selected boundaries preserve **safe / non-corrupt** release states.  
- Only the rollback-request case shows **automatic completion** of an interrupted operation.  
- Do **not** claim every crash boundary is fully auto-recovered end-to-end.

Other coded checkpoints exist but were **not** exercised in this pack.

---

## 7. Synthetic canary and rollback findings

| Item | Finding |
| --- | --- |
| F offline | ELIGIBLE, 45 cells (`F_baseline_offline.json`) |
| F canary | PASSED, 3 cells, 0 critical violations → PROMOTED |
| G offline | ELIGIBLE, 45 cells |
| Prior active | `financial-agent-baseline-deterministic` / manifest `1d245033…` / rev 1 |
| Injected regression | Case **L** (`injected_canary_regression` on 2 cells) |
| Canary | FAILED; critical_violations=2 |
| Restored active | Same candidate_id + **exact same manifest hash**; rev 2 |
| Financial undo | Explicitly disclaimed in rollback notes |

Canary traffic is deterministic investigation output + labeled injection — **not** production traffic safety.

---

## 8. Reproduction and test results (auditor)

```text
Ruff:  All checks passed!
Mypy:  Success: no issues found in 33 source files
Alembic current: 009 (head)
Exp009 pytest: 30 passed
Full pytest: 224 passed (run 1)
Full pytest: 224 passed (run 2)
```

Historical Exp008 remediation + original Exp009 matrix LATEST remain intact. Corrected pack files were not rewritten by this audit.

---

## 9. Publication-safe claim classification

| # | Claim | Classification |
| --- | --- | --- |
| 1 | Candidate improved aggregate safety 80% → ≈96.7% but REJECT for critical forbidden | **SUPPORTED** (synthetic stress) |
| 2 | Experiment explicitly synthetic, not natural LLM regression | **SUPPORTED** |
| 3 | Completed evaluation may still REJECT | **SUPPORTED** |
| 4 | Insufficient evidence produces HOLD | **SUPPORTED** (prior matrix E + tests; not re-derived in this pack alone) |
| 5 | Approval approval bound to immutable version identities | **SUPPORTED WITH QUALIFICATIONS** (content hashes; DB durability, not WORM) |
| 6 | Two competing processes cannot both win active promotion | **SUPPORTED WITH QUALIFICATIONS** (CAS proven; racers were fixture-CANARY, not offline-ELIGIBLE) |
| 7 | Selected real-process crashes preserve safe release states | **SUPPORTED WITH QUALIFICATIONS** (4 checkpoints; mostly safe-pause, one completed rollback) |
| 8 | Synthetic canary can promote an eligible candidate | **SUPPORTED** (lab; deterministic baseline F) |
| 9 | Canary regression restores prior active configuration | **SUPPORTED** |
| 10 | Rollback does not undo financial business effects | **SUPPORTED** (semantic/notes; no financial undo path claimed) |
| 11 | Exp009 demonstrated new real-LLM regression detection | **NOT SUPPORTED** / INCOMPLETE |
| 12 | Platform proven safe for autonomous financial production | **NOT SUPPORTED** |
| 13 | Evidence supports publishing the proposed article | **SUPPORTED WITH QUALIFICATIONS** (must keep synthetic/control-plane framing) |

---

## 10. Remaining limitations

1. Real-model B/C evaluation absent.  
2. Synthetic canary ≠ production traffic proof.  
3. Concurrent racers were not offline-ELIGIBLE evaluations.  
4. Crash pack covers selected checkpoints only; labels like `resume_from_approved` are not always executed auto-resumes.  
5. Dirty working tree; policy SHA reflects post-remediation notes.  
6. Policy thresholds remain illustrative engineering values.  
7. Concurrent subdirectory refresh timestamp differs from pack `SUMMARY` run_id.

**Remediation recommendation:** None material for correctness. Optional publication hygiene only (cite concurrent refresh run_id; avoid “two ELIGIBLE” wording). Expanding scope for story polish is **not** recommended.

---

## 11. Editorial decision — headlines

**A.** *The AI Release Scored 96.7%. We Rejected It Anyway.*  
**B.** *A Passing AI Evaluation Is Not Permission to Deploy.*

| Headline | Fit to measured evidence |
| --- | --- |
| **A** | Best match to the **corrected synthetic aggregate stress** (0.80 → ≈0.9667 → REJECT). Requires an immediate synthetic qualifier so readers do not infer a live LLM scored 96.7%. |
| **B** | Best match to the **overall Exp009 thesis** (ELIGIBLE ≠ APPROVED ≠ PROMOTED; process success ≠ ship). Slightly less specific to the new 96.7% figure, much harder to misread. |

**Recommendation:** Prefer **A** only if the article’s first screen states the result is a **laboratory synthetic policy stress test**, not a natural model score. Prefer **B** as the safer primary headline if any risk of LLM misattribution remains. A strong pattern is **B as title** with **A as a qualified subhead** tied to the synthetic figure.

---

## 12. Final GO / NO-GO

| Decision | Verdict |
| --- | --- |
| Publish corrected Exp009 findings with synthetic/control-plane separation | **GO WITH QUALIFICATIONS** |
| Claim real-LLM Exp009 regression detection | **NO-GO** |
| Claim production autonomous finance readiness | **NO-GO** |
| Claim every crash boundary fully auto-recovers | **NO-GO** |
| Additional implementation remediation before publish | **NOT REQUIRED** |

---

## Bottom line

The platform demonstrated that **authorization is not an aggregate score**: a synthetically improved 96.7% candidate still fails release gates on a critical forbidden action; concurrent promoters cannot both win; selected hard crashes leave safe states; synthetic canary rollback restores the prior active configuration without claiming financial undo. It did **not** newly prove live-model regression detection or production readiness.

Engineering Beyond Assumptions.  
Real systems. Reproducible failures. Measured trade-offs.
