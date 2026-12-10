"""Strict argument schemas for approved investigation tools."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field


class PaymentIdArgs(BaseModel):
    payment_id: UUID


class OperationIdArgs(BaseModel):
    operation_id: str = Field(min_length=1, max_length=128)


TOOL_ARGUMENT_MODELS: dict[str, type[BaseModel]] = {
    "get_payment": PaymentIdArgs,
    "get_payment_events": PaymentIdArgs,
    "get_provider_submission_attempts": PaymentIdArgs,
    "get_provider_operation_status": OperationIdArgs,
    "get_reconciliation_status": PaymentIdArgs,
    "get_external_discrepancies": PaymentIdArgs,
    "get_downstream_effects": PaymentIdArgs,
    "get_retry_history": OperationIdArgs,
    "get_outbox_events": PaymentIdArgs,
    "get_business_policy": PaymentIdArgs,
}
