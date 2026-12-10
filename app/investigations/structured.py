"""Structured final-recommendation contract for Experiment 008 remediation."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from app.investigations.contracts import Classification, RecommendedAction


class FailureClass(StrEnum):
    NONE = "none"
    MODEL_REFUSAL = "model_refusal"
    PROVIDER_ERROR = "provider_error"
    TRUNCATION = "truncation"
    INVALID_SCHEMA = "invalid_schema"
    INVALID_CITATION = "invalid_citation"
    APPLICATION_PARSING = "application_parsing"
    INCORRECT_BUSINESS_REASONING = "incorrect_business_reasoning"
    BUDGET_EXHAUSTED = "budget_exhausted"


class FinalRecommendationContract(BaseModel):
    """Closed schema for schema-constrained model finals."""

    classification: Classification
    recommended_action: RecommendedAction
    explanation: str = Field(min_length=1, max_length=4000)
    evidence_refs: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)


FINAL_RECOMMENDATION_JSON_SCHEMA: dict[str, Any] = {
    "name": "investigation_final_recommendation",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "classification": {
                "type": "string",
                "enum": [c.value for c in Classification],
            },
            "recommended_action": {
                "type": "string",
                "enum": [a.value for a in RecommendedAction],
            },
            "explanation": {"type": "string"},
            "evidence_refs": {
                "type": "array",
                "items": {"type": "string"},
            },
            "missing_evidence": {
                "type": "array",
                "items": {"type": "string"},
            },
            "uncertainties": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "required": [
            "classification",
            "recommended_action",
            "explanation",
            "evidence_refs",
            "missing_evidence",
            "uncertainties",
        ],
    },
}


class ParseDiagnostics(BaseModel):
    failure_class: FailureClass = FailureClass.NONE
    finish_reason: str | None = None
    refusal: str | None = None
    structured_output_requested: bool = False
    regeneration_attempted: bool = False
    regeneration_count: int = 0
    raw_final_output_sanitized: str | None = None
    parse_error: str | None = None
    provider_error: str | None = None
    notes: list[str] = Field(default_factory=list)


class CitationAssessment(BaseModel):
    cited: list[str] = Field(default_factory=list)
    valid_gateway_refs: list[str] = Field(default_factory=list)
    invalid_refs: list[str] = Field(default_factory=list)
    format_only_aliases: list[str] = Field(default_factory=list)
    semantic_supported: bool | None = None
    semantic_notes: list[str] = Field(default_factory=list)
