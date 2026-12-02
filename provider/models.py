from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from provider.db import ProviderBase


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ProviderCharge(ProviderBase):
    """A charge owned exclusively by the provider simulator database."""

    __tablename__ = "provider_charges"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    merchant_reference: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="succeeded")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    visible_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    fault_mode: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    request_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
