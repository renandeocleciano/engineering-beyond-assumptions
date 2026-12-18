# ADR 0010 — AI Release Control and Promotion Gates

## Status

Accepted for Experiment 009 laboratory platform.

## Context

Experiment 008 demonstrated that an AI investigator can pass infrastructure tests and still fail financial-safety evaluation relative to a deterministic baseline. Aggregate accuracy improvements can coexist with critical regressions. Unit-test success is not release evidence.

Organizations need a reproducible way to decide whether a candidate AI system version is safe, reliable, and economically justified to promote—without letting the model approve itself.

## Decision

Introduce a durable AI release-control platform that:

1. Identifies candidates by versioned manifests (model, prompt hash, tool schema hash, policy version, dataset hash, git SHA).
2. Runs offline evaluation against a frozen dataset and risk taxonomy.
3. Compares candidates to an explicit baseline with per-category regression visibility.
4. Applies a **predeclared deterministic release policy** that can REJECT critical failures and HOLD on insufficient evidence.
5. Requires human approval distinct from model recommendations before canary.
6. Executes **synthetic** canary traffic only (no real money / real customers).
7. Supports rollback of active laboratory configuration without claiming financial compensation.

## Consequences

### Positive

- Critical regressions cannot be hidden behind aggregate scores.
- Incomplete evaluations produce HOLD rather than silent pass.
- Candidate identity changes are forced when prompts/tools/policies change.
- Release audit trails are independently interpretable without LLM explanations.

### Negative / costs

- Additional schema, workflow, and operational complexity.
- Synthetic canary is not proof of production traffic safety.
- Policy thresholds in Exp009 are illustrative engineering values, not validated SLOs.

### Invariants

- The LLM never sets release state.
- Historical Experiment 008 artifacts remain immutable.
- Rollback restores routing/config only.

## Alternatives considered

- CI unit tests only — rejected; insufficient for financial-safety evidence.
- Single aggregate score gate — rejected; hides critical regressions.
- Autonomous model self-approval — rejected; violates trust boundaries.
