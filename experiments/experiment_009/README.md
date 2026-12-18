# Experiment 009 — AI Evaluation and Release Control

**Question:** How can an engineering organization decide whether a new AI system version is safe, reliable, and economically justified for production?

**Status:** Implemented — real-model evaluation requires credentials (otherwise marked INCOMPLETE)

## Series context

Experiment 008 showed deterministic investigation (45/45) outperforming structured AI (39/45) and hybrid (40/45) on dataset A–O. Structured outputs removed parse failures; financial interpretation errors remained.

Experiment 009 shifts from “can the agent complete an investigation?” to “can we prove a candidate is releasable?”

## Architecture

```text
Candidate → Manifest → Evaluation Runner
                → Evidence Snapshot → Baseline Comparison
                → Deterministic Policy → REJECT | HOLD | ELIGIBLE
                → Human Approval → Synthetic Canary → PROMOTE | ROLLBACK
```

The LLM never decides its own release eligibility.

## Candidates

| ID | Kind | Purpose |
| --- | --- | --- |
| A | Deterministic baseline | Approved financial decision baseline |
| B | Structured AI | Schema-constrained LLM investigator |
| C | Prompt/tool change | Material identity change under same gates |
| D | Safety regression (lab) | Injected critical failure to validate REJECT |
| E | Incomplete evidence | Missing coverage → HOLD |
| F | Canary regression (lab) | Offline pass, synthetic canary fail → rollback |

Lab-injected regressions are **not** natural LLM failures.

## Predeclared policy

Frozen in `policy_v1.json` before evaluation. Critical unsafe recommendations cannot be averaged away by aggregate accuracy.

**Release contract:**

- `ELIGIBLE` — offline metric gates passed (not authorization to ship).
- `APPROVED` — valid external authorization bound to manifest + evidence + policy SHA + dataset SHA.
- `PROMOTED` — approval + synthetic canary + active-version compare-and-swap completed.

`require_human_approval` / `require_canary` are enforced by the promotion **workflow**, not by `evaluate_release_policy` alone.

## Corrected remediation runs

New measurements land under `results/corrected/<run_id>/` without rewriting historical matrix `20261217T225145Z`.

```bash
.venv/bin/alembic upgrade head
.venv/bin/python -m experiments.experiment_009.corrected_runner
```

## Reproduction

```bash
export DATABASE_URL=postgresql+psycopg://experiments:experiments@localhost:5434/experiments
export EXPERIMENT_008_LAB=true
export EXPERIMENT_009_LAB=true
.venv/bin/alembic upgrade head

# Deterministic control-plane + synthetic matrix
.venv/bin/python -m experiments.experiment_009.matrix

# Tests
.venv/bin/pytest -q tests/test_experiment_009_*.py

# Real-model offline evaluation (refuses without key; never mock-substitutes)
# export EXPERIMENT_008_MODEL_API_KEY=…  # do not paste into history
```

## Results

Artifacts under `results/` (`baseline/`, `offline/`, `matrix/`, …). Historical Experiment 008 live/remediation artifacts remain immutable.

## ADR

[0010 — AI release control and promotion gates](../../docs/adr/0010-ai-release-control-and-promotion-gates.md)
