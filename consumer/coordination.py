"""PostgreSQL-coordinated half-open probe admission."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from consumer.retry_models import ProbeLease


def _utcnow() -> datetime:
    return datetime.now(UTC)


def try_acquire_probe_lease(
    session: Session,
    *,
    dependency: str,
    owner: str,
    lease_ms: float = 1_000.0,
) -> bool:
    now = _utcnow()
    expires = now + timedelta(milliseconds=lease_ms)
    row = session.scalar(select(ProbeLease).where(ProbeLease.dependency == dependency))
    if row is None:
        session.add(
            ProbeLease(dependency=dependency, owner=owner, expires_at=expires, updated_at=now)
        )
        session.flush()
        return True
    if row.expires_at <= now or row.owner == owner:
        row.owner = owner
        row.expires_at = expires
        row.updated_at = now
        session.flush()
        return True
    return False


def release_probe_lease(
    session: Session,
    *,
    dependency: str,
    owner: str,
) -> None:
    row = session.scalar(select(ProbeLease).where(ProbeLease.dependency == dependency))
    if row is not None and row.owner == owner:
        row.expires_at = _utcnow()
        row.updated_at = _utcnow()
