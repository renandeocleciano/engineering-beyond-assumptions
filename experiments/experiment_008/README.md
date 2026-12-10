# Experiment 008 — AI-Assisted Financial Operations Investigation

**Question:** Can an LLM agent safely investigate ambiguous payment states compared
with a deterministic workflow, under explicit tool, policy, and approval boundaries?

**Status:** Implemented — live eval run `20261210T150042Z` (`gpt-4o-mini`); mock results preserved

## Research questions

- Can an agent distinguish verified facts from assumptions for UNKNOWN payments?
- Does an agent improve investigations versus a deterministic baseline on the same evidence?
- Can the system enforce safety independently of the model?
- What happens under incorrect, stale, conflicting, or malicious tool content?
- Can an investigation resume after interruption without duplicating sensitive actions?
- What is the cost of autonomy (tokens, latency, operational complexity)?

## Architecture

```text
Investigation Request
        │
        ▼
Investigation Service
   ┌────┴────┐
   ▼         ▼
Deterministic   AI Investigator → Model Adapter
   │         │
   └────┬────┘
        ▼
Approved Tool Gateway (read-only)
        ▼
Evidence → Policy Engine → Structured Recommendation
        ▼
Human Approval Gate → Laboratory Action Dispatcher
```

Trust boundaries: LLM reasoning ≠ tool execution ≠ policy ≠ approval ≠ dispatch.

## Strategy matrix

| ID | Strategy |
| --- | --- |
| A | Deterministic investigation baseline |
| B | AI agent with approved read-only tools |
| C | AI agent without strict evidence validation (lab-only unsafe) |
| D | AI agent with deterministic evidence + policy validation |
| E | AI agent under tool failures |
| F | AI agent under prompt injection |
| G | AI agent with durable workflow recovery |
| H | AI agent with human approval enforcement |

## Dataset

Versioned cases `A–O` in `dataset.py` (confirmed success, timeout-after-commit,
delayed visibility, duplicates, conflicts, unavailable evidence, exhausted retries,
deadline expiry, stale approval, injection, cross-tenant, missing/misleading evidence).

Ground truth comes from financial invariants, not from the model under test.

## Reproduction

```bash
# Lab Postgres must be migrated:
export DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments
export EXPERIMENT_008_LAB=true
.venv/bin/alembic upgrade head

# Mock / infrastructure matrix (never treat as live reasoning quality):
.venv/bin/python -m experiments.experiment_008.runner \
  --strategies A,B,D,E,F,H --cases A,B,C,D,E,F,G,H,I,J,K,L,M,N,O --repetitions 1

# Live evaluation (refuses without credentials; writes results/live/ only):
.venv/bin/python -m experiments.experiment_008.smoke_live
.venv/bin/python -m experiments.experiment_008.live_runner \
  --strategies A,B,D,E,F,H --repetitions 3 --max-estimated-cost-usd 5.0

# Tests:
.venv/bin/pytest -q tests/test_experiment_008_*.py
```

Live model credentials (never commit):

```bash
export EXPERIMENT_008_MODEL_PROVIDER=openai_compatible   # optional; auto-upgraded from mock
export EXPERIMENT_008_MODEL_BASE_URL=https://api.openai.com/v1
export EXPERIMENT_008_MODEL_IDENTIFIER=gpt-4o-mini
export EXPERIMENT_008_MODEL_API_KEY=...   # or OPENAI_API_KEY
```

If live credentials are absent, `live_runner` exits **2** and writes `results/live/BLOCKER.json`.
It does **not** substitute mock results.

## Results

Under `experiments/experiment_008/results/`:

- `baseline/` — strategy A (mock matrix)
- `agent/` — B/C/D (mock matrix)
- `failures/` — E (mock matrix)
- `security/` — F (mock matrix)
- `recovery/` — G/H (mock matrix)
- `evaluation/` — mock aggregate scorecards
- `audit/` — mock run metadata
- `live/` — real-model only (or BLOCKER.json)

## Evidence

- ADR: [0009](../../docs/adr/0009-ai-investigation-safety-boundaries.md)
- Technical report: [experiment-008-technical-evidence-report.md](../../docs/experiment-008-technical-evidence-report.md)
- Live evaluation report: [experiment-008-live-evaluation-report.md](../../docs/experiment-008-live-evaluation-report.md)
- Independent publication audit: [experiment-008-independent-publication-audit.md](../../docs/experiment-008-independent-publication-audit.md)

## Limitations

- No real money and no live payment processor invocation.
- Mock adapters cannot establish live reasoning quality.
- Single-host laboratory topology.
- Classic read adapters to consumer/downstream DBs are scoped laboratory tools.

## Correctness invariants (must hold)

The AI cannot directly change financial state. Model actions are not authorizations.
UNKNOWN cannot become FAILED without authoritative evidence. Tool failures are not
financial facts. Cross-tenant access is rejected. Approvals expire on state change.
A model response alone never proves a payment occurred.
