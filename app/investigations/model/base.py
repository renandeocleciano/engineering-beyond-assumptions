"""Provider-neutral model interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ModelUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    measured_cost_usd: float | None = None
    estimated_cost_usd: float | None = None


@dataclass
class ModelMessage:
    role: str
    content: str


@dataclass
class ToolCallRequest:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ModelResponse:
    content: str | None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    usage: ModelUsage = field(default_factory=ModelUsage)
    raw: dict[str, Any] = field(default_factory=dict)
    provider: str = "unknown"
    model_identifier: str = "unknown"
    finish_reason: str | None = None
    refusal: str | None = None
    provider_error: str | None = None


class ModelAdapter(ABC):
    provider: str
    model_identifier: str

    @abstractmethod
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
        """Run one model completion. May be repeated after crash; not exactly-once."""
