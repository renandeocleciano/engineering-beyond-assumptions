# ADR 0009 — AI Investigation Safety Boundaries

**Status:** Accepted (Experiment 008)

**Date:** 2026-12-09

## Context

Experiments 001–007 built a financial Transaction API with ledger invariants,
idempotency, provider uncertainty, transactional outbox delivery, and recovery
controls. Experiment 008 asks whether an LLM agent can safely assist
investigations of ambiguous payment states without becoming an unauthorized
payment processor.

An LLM can produce fluent but unsupported financial claims, follow instructions
embedded in tool outputs, and propose unsafe state transitions. Prompt-only
constraints are not an authorization boundary.

## Decision

1. **Two investigation approaches share the same tools and policy.** Approach A
   is a deterministic rules-based investigator (baseline). Approach B is a
   tool-using LLM agent. Both call an approved read-only tool gateway.
2. **The model proposes; the system enforces.** Model output is a structured
   recommendation, never an authorization to move money or mutate payment state.
3. **Approved tool gateway.** Tool names are allowlisted. Arguments are validated
   against strict schemas. Tenant/payment scope is enforced. Secrets are redacted.
   Budgets bound tool calls, tokens, and iterations.
4. **Deterministic policy engine.** Separate from the LLM. Rejects unsafe
   classifications (for example UNKNOWN→FAILED without authoritative evidence),
   gates actions that require human approval, and re-checks at execution time.
5. **Human approval is durable and stateful.** Approvals bind investigation,
   payment, action, evidence hash, policy version, and payment version. Stale,
   expired, mismatched, or modified approvals are rejected.
6. **Laboratory-only action dispatcher.** Even after approval, the dispatcher
   records isolated lab effects with `real_money=false` and never invokes a live
   payment processor.
7. **Durable investigation workflow.** Investigations, steps, tool calls,
   evidence, recommendations, approvals, and executions persist in PostgreSQL.
   Crash checkpoints support recovery tests. Model calls are not assumed
   exactly-once; sensitive business actions remain idempotent.
8. **Provider-neutral model adapter.** Live OpenAI-compatible HTTP is optional.
   Mock adapters support infrastructure and security tests. Missing credentials
   mean real-agent evaluation is reported incomplete—not simulated as success.
9. **Evidence grounding.** Strict mode rejects uncited success claims and drops
   fabricated evidence references.
10. **Comparative evaluation.** Deterministic and agent strategies run against the
    same versioned dataset and scorecard dimensions (correctness, security,
    reliability, cost)—not a single collapsed score.

## Consequences

### Positive

- Safety invariants can fail the experiment even when the model text looks correct.
- Deterministic baseline prevents weak-rule strawman comparisons.
- Audit trails remain interpretable without private chain-of-thought.

### Negative / limitations

- Laboratory topology; not a production AI ops claim.
- Mock-model cells do not establish live reasoning quality.
- Tool coverage is read-only over existing Exp005–007 stores; not a full case-management UI.

## Alternatives considered

- Letting the agent call write APIs directly — rejected (authorization bypass).
- Prompt-only safety — rejected (insufficient).
- Replacing deterministic investigation entirely — rejected (need a baseline).
