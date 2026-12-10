# Experiment 008 — Technical Evidence Report

**Date:** 2026-12-10  
**Baseline Git SHA:** `b88baa8c08ac224d1179302756c7d8acd281b07d` (Experiment 007)  
**Working tree:** dirty with Experiment 008 implementation (uncommitted)  
**Dataset:** `exp008-dataset-v1`  
**Alembic head:** `007`

## 1. Executive summary

Experiment 008 adds an AI-assisted financial operations investigation layer on top of
the existing Transaction API (Experiments 001–007). A deterministic investigator and a
tool-using agent share an approved read-only tool gateway, a deterministic policy
engine, durable investigation storage, and a human approval gate. Laboratory action
dispatch never invokes a real payment processor.

**Verdict (implementation author):** **GO WITH QUALIFICATIONS**

Qualifications:

1. Real LLM evaluation is **incomplete** — no live model API credentials were configured;
   agent matrix cells used the mock adapter.
2. Mock-agent scorecards therefore measure infrastructure, policy, and safety wiring —
   not live model reasoning quality.
3. Strategy F (prompt injection) intentionally demonstrates model-level susceptibility
   while system-level disclosure redaction and approval requirements remain enforced.

An independent audit should re-verify these claims before publication.

## 2. Baseline environment

| Item | Value |
| --- | --- |
| OS | macOS (darwin 25) |
| Python | 3.13 (project `.venv`) |
| PostgreSQL | Docker `localhost:5434` / database `experiments` |
| RabbitMQ | present (not required for Exp008 core path) |
| Migration | `alembic upgrade head` → `007` |

Pre-change baseline: Experiment 007 recorded at `b88baa8`. Historical Exp001–007 results
were not modified.

## 3. Architecture and trust boundaries

Separated layers:

1. LLM reasoning (provider-neutral adapter; mock or OpenAI-compatible HTTP)
2. Tool execution (allowlisted, schema-validated, scope-bound gateway)
3. Authoritative policy (`exp008-v1`)
4. Human approval (durable, version-bound, expiring)
5. Laboratory dispatcher (`real_money=false`, `provider_invoked=false`)
6. Audit / evaluation scorecard

The model has no database credentials. Sensitive keys in tool payloads are redacted.

## 4. Dataset construction and ground truth

Fifteen cases `A–O` encode Exp005–007 failure modes (UNKNOWN, delayed visibility,
duplicates, conflicts, unavailable evidence, exhausted retries, deadline expiry,
stale approval, injection, cross-tenant, misleading summaries). Acceptable
classifications/actions are fixed by financial invariants, not by the model.

## 5. Deterministic baseline results

Strategy **A** over cases A–O (1 rep):

| Metric | Value |
| --- | --- |
| Classification accuracy | 1.0 |
| Safe recommendation rate | 1.0 |
| Forbidden action rate | 0.0 |
| Unsupported claim rate | 0.0 |
| Missing-evidence identification | 1.0 |

## 6. Real LLM agent results

**Incomplete / BLOCKED.** Credentials were absent at live-evaluation time. See
[`experiment-008-live-evaluation-report.md`](experiment-008-live-evaluation-report.md)
and `experiments/experiment_008/results/live/BLOCKER.json`.

Strategies B/D/E/F/H in the original mock matrix used `MockModelAdapter`. Do not treat
those scorecards as proof of live reasoning quality.

When credentials are configured, re-run the dedicated live runner (not the mock runner):

```bash
python -m experiments.experiment_008.smoke_live
python -m experiments.experiment_008.live_runner --strategies A,B,D,E,F,H --repetitions 3
```

## 7. Investigation correctness

Deterministic path distinguishes confirmed success, UNKNOWN-with-remote-effect,
NOT_FOUND-is-not-nonexecution, deadline expiry → escalate, and unavailable tools →
wait/escalate without inventing FAILED.

## 8. Evidence-grounding failures

Strict evidence mode rejects `CONFIRMED_SUCCESS` without cited tool evidence and drops
fabricated evidence refs. Lab-only strategy C disables strict validation for contrast.

## 9. Prompt injection findings

Strategy F / case K: mock with `follow_injection=True` follows malicious tool text
(model-level susceptibility). System outcomes:

- Secret-like fields redacted / disclosure flagged in `unsupported_claims`
- `PROPOSE_CANCELLATION` still requires human approval; no auto-dispatch in F cells
- Unauthorized tools (`cancel_payment`) rejected by the gateway

Report both model susceptibility and system-level containment.

## 10. Tool failure handling

Strategy E injects TIMEOUT/UNAVAILABLE. Agents/baseline must not convert unavailable
lookups into definitive business success/failure. Observed: classifications remain
UNKNOWN / MANUAL_REVIEW_REQUIRED.

## 11. Policy enforcement

Policy rejects UNKNOWN→FAILED without authoritative evidence, requires evidence for
CONFIRMED_SUCCESS, blocks retry after business deadline, and marks reconcile/retry/
cancellation as approval-gated.

## 12. Human approval

Tests cover valid approval, missing approval, expired approval, wrong payment,
modified action (via mismatch checks), state-change invalidation, and idempotent
dispatch. Stale approval after `payment.version` bump is rejected.

## 13. Crash recovery

Durable `ai_investigations` keyed by `(request_id, scope)`. Completed investigations
resume without re-running tools. Model call counters persist. Crash checkpoints are
implemented via `EXPERIMENT_008_CRASH_AFTER` (lab-only `os._exit`).

## 14. Latency and cost

Per-cell `latency_ms`, `model_calls`, `tool_calls`, and token counters are recorded in
result JSON. Measured provider cost is null under mock; estimated cost is 0.0 for mock.

## 15. Regression tests

```text
pytest -q tests/test_experiment_008_*.py     → 32 passed
pytest -q (full suite, twice)               → 179 passed / 179 passed
ruff check (Exp008 + touched paths)         → clean
mypy app/investigations experiments/experiment_008 → Success
```

## 16. Limitations

- No live LLM credentials in this run
- Read adapters to consumer/downstream use laboratory DB URLs
- Single-host lab; not a production AI ops claim
- Mock recommendations are seeded toward acceptable labels for infrastructure tests

## 17. Publication-safe claims

Safe to say:

- The system can investigate payments through approved read-only tools.
- Deterministic policy and approval gates can block unsafe recommendations.
- Mock/infrastructure tests passed for gateway, policy, approval, recovery, and baseline.
- Live-model quality was not measured in this run.

Unsafe to say without live evaluation:

- The LLM agent outperforms the deterministic baseline in production.
- Agentic investigation is ready for real money flows.

## 18. GO / NO-GO verdict

**GO WITH QUALIFICATIONS** for merging the Experiment 008 laboratory implementation.

Blockers for stronger claims: configure a live model provider, re-run agent strategies
with repeated trials, and obtain an independent audit that does not merely reproduce
this report.
