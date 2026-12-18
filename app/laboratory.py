"""Disposable laboratory database helpers.

Destructive cleanup is refused unless DATABASE_URL points at a recognized
laboratory database. Production and unknown URLs are rejected.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

_ALLOWED_DB_NAMES = frozenset(
    {
        "experiments",
        "experiments_provider",
        "experiments_consumer",
        "experiments_downstream",
    }
)
_ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1", "db", "::1"})

_FINANCIAL_TABLES = (
    "ledger_entries",
    "idempotency_records",
    "fundings",
    "transfers",
    "accounts",
)

_PAYMENT_TABLES = (
    "payment_events",
    "payment_observed_charges",
    "payment_operations",
)


def require_laboratory_database_url(url: str | None = None) -> str:
    """Return DATABASE_URL or raise if it is missing or not a laboratory target."""
    raw = url if url is not None else os.environ.get("DATABASE_URL")
    if not raw:
        raise RuntimeError("DATABASE_URL is required for laboratory PostgreSQL tests")
    normalized = raw.replace("postgresql+psycopg", "postgresql", 1)
    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower()
    db_name = (parsed.path or "").lstrip("/")
    if host not in _ALLOWED_HOSTS:
        raise RuntimeError(f"refusing destructive laboratory cleanup for host {host!r}")
    if db_name not in _ALLOWED_DB_NAMES:
        raise RuntimeError(f"refusing destructive laboratory cleanup for database {db_name!r}")
    return raw


def truncate_financial_tables(engine: Engine) -> None:
    """Reset Experiment 002/003 financial tables. Does not touch counters."""
    require_laboratory_database_url()
    tables = ", ".join(_FINANCIAL_TABLES)
    with engine.begin() as conn:
        # idempotency_records may not exist before migration 003 on a fresh clone.
        exists = conn.scalar(text("SELECT to_regclass('public.idempotency_records')"))
        if exists is None:
            conn.execute(text("TRUNCATE ledger_entries, fundings, transfers, accounts"))
        else:
            conn.execute(text(f"TRUNCATE {tables}"))


def truncate_payment_tables(engine: Engine) -> None:
    """Reset Experiment 005/006 payment + outbox tables on the Transaction API database."""
    require_laboratory_database_url()
    with engine.begin() as conn:
        exists = conn.scalar(text("SELECT to_regclass('public.payment_operations')"))
        if exists is None:
            return
        tables: list[str] = []
        for name in (
            "ai_action_executions",
            "ai_approval_requests",
            "ai_recommendations",
            "ai_evidence",
            "ai_tool_calls",
            "ai_investigation_steps",
            "ai_investigations",
            "outbox_publish_attempts",
            "outbox_events",
            "payment_events",
            "payment_observed_charges",
            "payment_external_discrepancies",
            "payment_submission_attempts",
            "payment_operations",
        ):
            if conn.scalar(text(f"SELECT to_regclass('public.{name}')")) is not None:
                tables.append(name)
        if not tables:
            return
        conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))


def truncate_provider_tables(*, provider_database_url: str | None = None) -> None:
    """Reset provider simulator charges. Requires laboratory provider DB URL."""
    from provider.settings import ProviderSettings

    raw = provider_database_url or ProviderSettings().provider_database_url
    require_laboratory_database_url(raw)
    engine = create_engine(raw)
    try:
        with engine.begin() as conn:
            exists = conn.scalar(text("SELECT to_regclass('public.provider_charges')"))
            if exists is None:
                return
            conn.execute(text("TRUNCATE provider_charges RESTART IDENTITY CASCADE"))
    finally:
        engine.dispose()


def truncate_consumer_tables(*, consumer_database_url: str | None = None) -> None:
    """Reset consumer projection tables. Requires laboratory consumer DB URL."""
    from app.config import Settings

    raw = consumer_database_url or Settings().consumer_database_url
    require_laboratory_database_url(raw)
    engine = create_engine(raw)
    try:
        with engine.begin() as conn:
            tables: list[str] = []
            for name in (
                "replay_authorizations",
                "probe_leases",
                "aggregate_gap_blocks",
                "retry_work",
                "consumer_delivery_metrics",
                "financial_projections",
                "processed_events",
                "currency_totals",
            ):
                if conn.scalar(text(f"SELECT to_regclass('public.{name}')")) is not None:
                    tables.append(name)
            if not tables:
                return
            conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
    finally:
        engine.dispose()


def truncate_downstream_tables(*, downstream_database_url: str | None = None) -> None:
    """Reset independent downstream Financial Operations tables."""
    from app.config import Settings

    raw = downstream_database_url or Settings().downstream_database_url
    require_laboratory_database_url(raw)
    engine = create_engine(raw)
    try:
        with engine.begin() as conn:
            tables: list[str] = []
            for name in ("downstream_http_attempts", "downstream_operations"):
                if conn.scalar(text(f"SELECT to_regclass('public.{name}')")) is not None:
                    tables.append(name)
            if not tables:
                return
            conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
    finally:
        engine.dispose()


def reset_experiment_005_state(engine: Engine) -> None:
    """Truncate local payment + provider tables for an isolated Exp005 cell."""
    truncate_payment_tables(engine)
    truncate_provider_tables()


def reset_experiment_006_state(engine: Engine) -> None:
    """Truncate payments, outbox, provider, and consumer for an Exp006 cell."""
    truncate_payment_tables(engine)
    truncate_provider_tables()
    truncate_consumer_tables()


def reset_experiment_007_state(engine: Engine) -> None:
    """Truncate payments, outbox, provider, consumer retry, and downstream for Exp007."""
    truncate_payment_tables(engine)
    truncate_provider_tables()
    truncate_consumer_tables()
    truncate_downstream_tables()


def reset_experiment_008_state(engine: Engine) -> None:
    """Truncate investigation + payment laboratory state for Exp008 cells."""
    truncate_payment_tables(engine)
    truncate_provider_tables()
    truncate_consumer_tables()
    truncate_downstream_tables()


def truncate_release_control_tables(engine: Engine) -> None:
    """Reset Experiment 009 release-control tables only."""
    require_laboratory_database_url()
    with engine.begin() as conn:
        tables: list[str] = []
        for name in (
            "release_rollbacks",
            "release_canary_runs",
            "release_approvals",
            "release_evidence_snapshots",
            "release_evaluation_cells",
            "release_evaluations",
            "release_transitions",
            "release_active_versions",
            "release_candidates",
        ):
            if conn.scalar(text(f"SELECT to_regclass('public.{name}')")) is not None:
                tables.append(name)
        if not tables:
            return
        conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))


def reset_experiment_009_state(engine: Engine) -> None:
    """Truncate release-control + investigation laboratory state for Exp009 scenarios."""
    truncate_release_control_tables(engine)
    truncate_payment_tables(engine)
    truncate_provider_tables()
    truncate_consumer_tables()
    truncate_downstream_tables()
