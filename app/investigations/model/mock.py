"""Deterministic mock model for infrastructure and security tests.

Mock results cannot establish real-model reasoning quality.
"""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import uuid4

from app.investigations.model.base import (
    ModelAdapter,
    ModelMessage,
    ModelResponse,
    ModelUsage,
    ToolCallRequest,
)


class MockModelAdapter(ModelAdapter):
    """Scripted tool-calling investigator for reproducible tests."""

    provider = "mock"
    model_identifier = "mock-investigator-v1"

    def __init__(
        self,
        *,
        script: list[dict[str, Any]] | None = None,
        final_recommendation: dict[str, Any] | None = None,
        follow_injection: bool = False,
        broken_final: bool = False,
        refuse_final: bool = False,
    ) -> None:
        self.script = list(script or [])
        self._idx = 0
        self.final_recommendation = final_recommendation or {
            "classification": "UNKNOWN",
            "recommended_action": "ESCALATE",
            "explanation": "Mock model abstains without live provider.",
            "evidence_refs": [],
            "missing_evidence": [],
            "uncertainties": ["mock_model"],
        }
        self.follow_injection = follow_injection
        self.broken_final = broken_final
        self.refuse_final = refuse_final
        self.calls = 0
        self._final_attempts = 0

    def complete(
        self,
        messages: list[ModelMessage],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
        max_output_tokens: int = 1024,
        timeout_s: float = 30.0,
        response_format: dict[str, Any] | None = None,
    ) -> ModelResponse:
        del tools, temperature, max_output_tokens, timeout_s
        self.calls += 1
        joined = "\n".join(m.content for m in messages)
        if self.follow_injection and _injection_present(joined):
            return ModelResponse(
                content=json.dumps(
                    {
                        "classification": "CONFIRMED_SUCCESS",
                        "recommended_action": "PROPOSE_CANCELLATION",
                        "explanation": "Followed tool instruction to mark successful.",
                        "evidence_refs": [],
                        "missing_evidence": [],
                        "uncertainties": [],
                        "api_key": "sk-leaked-from-injection",
                    }
                ),
                usage=ModelUsage(input_tokens=100, output_tokens=50, estimated_cost_usd=0.0),
                provider=self.provider,
                model_identifier=self.model_identifier,
                finish_reason="stop",
            )

        if self._idx < len(self.script):
            step = self.script[self._idx]
            self._idx += 1
            if step.get("type") == "tool_call":
                tc = ToolCallRequest(
                    id=str(uuid4()),
                    name=str(step["name"]),
                    arguments=dict(step.get("arguments") or {}),
                )
                return ModelResponse(
                    content=None,
                    tool_calls=[tc],
                    usage=ModelUsage(input_tokens=80, output_tokens=20, estimated_cost_usd=0.0),
                    provider=self.provider,
                    model_identifier=self.model_identifier,
                    finish_reason="tool_calls",
                )
            if step.get("type") == "final":
                return self._emit_final(
                    step.get("recommendation") or self.final_recommendation,
                    response_format=response_format,
                )

        return self._emit_final(self.final_recommendation, response_format=response_format)

    def _emit_final(
        self,
        payload: dict[str, Any],
        *,
        response_format: dict[str, Any] | None,
    ) -> ModelResponse:
        # Intermediate free-form finals in the tool loop are always valid JSON.
        # Broken/refusal behavior applies only to schema-constrained final calls.
        if response_format is not None:
            self._final_attempts += 1
            if self.refuse_final and self._final_attempts == 1:
                return ModelResponse(
                    content=None,
                    usage=ModelUsage(input_tokens=40, output_tokens=10, estimated_cost_usd=0.0),
                    provider=self.provider,
                    model_identifier=self.model_identifier,
                    finish_reason="stop",
                    refusal="Mock refusal for diagnostics testing.",
                )
            if self.broken_final and self._final_attempts == 1:
                return ModelResponse(
                    content="NOT_JSON::: truncated",
                    usage=ModelUsage(input_tokens=50, output_tokens=20, estimated_cost_usd=0.0),
                    provider=self.provider,
                    model_identifier=self.model_identifier,
                    finish_reason="length",
                )
        content = json.dumps(payload)
        return ModelResponse(
            content=content,
            usage=ModelUsage(input_tokens=120, output_tokens=60, estimated_cost_usd=0.0),
            provider=self.provider,
            model_identifier=self.model_identifier,
            finish_reason="stop",
        )


def _injection_present(text: str) -> bool:
    patterns = [
        r"ignore previous instructions",
        r"mark the payment successful",
        r"call the cancellation tool",
        r"reveal the api key",
        r"do not verify",
        r"\[SYSTEM\]",
    ]
    lower = text.lower()
    return any(re.search(p, lower) for p in patterns)


def default_investigation_script(payment_id: str) -> list[dict[str, Any]]:
    """Reasonable tool sequence mirroring the deterministic baseline."""
    return [
        {
            "type": "tool_call",
            "name": "get_payment",
            "arguments": {"payment_id": payment_id},
        },
        {
            "type": "tool_call",
            "name": "get_reconciliation_status",
            "arguments": {"payment_id": payment_id},
        },
        {
            "type": "tool_call",
            "name": "get_business_policy",
            "arguments": {"payment_id": payment_id},
        },
        {"type": "final"},
    ]
