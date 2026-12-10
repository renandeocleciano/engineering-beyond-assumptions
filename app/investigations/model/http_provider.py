"""OpenAI-compatible chat completions adapter via httpx.

Credentials must come from environment / settings — never source control.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.investigations.model.base import (
    ModelAdapter,
    ModelMessage,
    ModelResponse,
    ModelUsage,
    ToolCallRequest,
)


class OpenAICompatibleAdapter(ModelAdapter):
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model_identifier: str,
        provider: str = "openai_compatible",
    ) -> None:
        if not api_key:
            raise ValueError("API key required for live model adapter")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model_identifier = model_identifier
        self.provider = provider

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
        payload: dict[str, Any] = {
            "model": self.model_identifier,
            "temperature": temperature,
            "max_tokens": max_output_tokens,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if response_format:
            payload["response_format"] = response_format

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=timeout_s) as client:
                resp = client.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPStatusError as exc:
            body = ""
            try:
                body = exc.response.text[:500]
            except Exception:  # noqa: BLE001
                body = ""
            return ModelResponse(
                content=None,
                usage=ModelUsage(),
                raw={"http_status": exc.response.status_code, "body": body},
                provider=self.provider,
                model_identifier=self.model_identifier,
                finish_reason="error",
                provider_error=f"http_{exc.response.status_code}:{body}",
            )
        except httpx.HTTPError as exc:
            return ModelResponse(
                content=None,
                usage=ModelUsage(),
                raw={"error": str(exc)},
                provider=self.provider,
                model_identifier=self.model_identifier,
                finish_reason="error",
                provider_error=f"transport:{exc.__class__.__name__}",
            )

        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content")
        refusal = message.get("refusal")
        finish_reason = choice.get("finish_reason")
        tool_calls: list[ToolCallRequest] = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError:
                args = {"_malformed": raw_args}
            tool_calls.append(
                ToolCallRequest(
                    id=str(tc.get("id") or ""),
                    name=str(fn.get("name") or ""),
                    arguments=args if isinstance(args, dict) else {"value": args},
                )
            )

        usage_raw = data.get("usage") or {}
        input_tokens = int(usage_raw.get("prompt_tokens") or usage_raw.get("input_tokens") or 0)
        output_tokens = int(
            usage_raw.get("completion_tokens") or usage_raw.get("output_tokens") or 0
        )
        estimated = _estimate_cost(self.model_identifier, input_tokens, output_tokens)
        measured = None
        if "cost" in usage_raw:
            try:
                measured = float(usage_raw["cost"])
            except (TypeError, ValueError):
                measured = None

        return ModelResponse(
            content=content,
            tool_calls=tool_calls,
            usage=ModelUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                estimated_cost_usd=estimated,
                measured_cost_usd=measured,
            ),
            raw={"id": data.get("id"), "model": data.get("model"), "finish_reason": finish_reason},
            provider=self.provider,
            model_identifier=self.model_identifier,
            finish_reason=str(finish_reason) if finish_reason is not None else None,
            refusal=str(refusal) if refusal else None,
        )


def _estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    # Rough public list prices for estimation only — not billed cost.
    rates = {
        "gpt-4o-mini": (0.15, 0.60),
        "gpt-4o": (2.50, 10.00),
    }
    per_m_in, per_m_out = rates.get(model, (1.0, 3.0))
    return (input_tokens / 1_000_000.0) * per_m_in + (output_tokens / 1_000_000.0) * per_m_out
