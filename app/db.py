from __future__ import annotations

import math
import time
from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import Pool

from app.config import Settings

_settings = Settings()
engine = create_engine(
    _settings.database_url,
    pool_pre_ping=True,
    pool_size=_settings.db_pool_size,
    max_overflow=_settings.db_max_overflow,
    pool_timeout=_settings.db_pool_timeout,
    pool_recycle=_settings.db_pool_recycle,
)
SessionLocal = sessionmaker(engine)


class Base(DeclarativeBase):
    pass


def _percentile_ms(samples_s: list[float], fraction: float) -> float | None:
    if not samples_s:
        return None
    ordered = sorted(samples_s)
    index = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * fraction) - 1))
    return round(ordered[index] * 1000.0, 3)


class PoolMetrics:
    """In-process SQLAlchemy pool counters for Experiment 004.

    ``checkout_wait_s`` approximates time spent inside ``QueuePool._do_get``
    (queue wait plus new-connection establish when applicable). Hold duration is
    checkout→checkin wall time for each pooled connection use.
    """

    def __init__(self) -> None:
        self.checkouts = 0
        self.checkins = 0
        self.peak_checked_out = 0
        self.pool_timeouts = 0
        self.acquisition_failures = 0
        self._checked_out = 0
        self.hold_s: list[float] = []
        self.checkout_wait_s: list[float] = []
        self._hold_cap = 50_000
        self._wait_cap = 50_000

    def snapshot(self) -> dict[str, object]:
        return {
            "checkouts": self.checkouts,
            "checkins": self.checkins,
            "checked_out": self._checked_out,
            "peak_checked_out": self.peak_checked_out,
            "pool_timeouts": self.pool_timeouts,
            "acquisition_failures": self.acquisition_failures,
            "hold_duration_ms": {
                "p50": _percentile_ms(self.hold_s, 0.50),
                "p95": _percentile_ms(self.hold_s, 0.95),
                "p99": _percentile_ms(self.hold_s, 0.99),
                "sample_count": len(self.hold_s),
            },
            "checkout_wait_ms": {
                "p50": _percentile_ms(self.checkout_wait_s, 0.50),
                "p95": _percentile_ms(self.checkout_wait_s, 0.95),
                "p99": _percentile_ms(self.checkout_wait_s, 0.99),
                "sample_count": len(self.checkout_wait_s),
            },
        }

    def reset(self) -> None:
        self.checkouts = 0
        self.checkins = 0
        self.peak_checked_out = 0
        self.pool_timeouts = 0
        self.acquisition_failures = 0
        self._checked_out = 0
        self.hold_s = []
        self.checkout_wait_s = []

    def record_hold(self, seconds: float) -> None:
        if len(self.hold_s) < self._hold_cap:
            self.hold_s.append(seconds)

    def record_wait(self, seconds: float) -> None:
        if len(self.checkout_wait_s) < self._wait_cap:
            self.checkout_wait_s.append(seconds)


pool_metrics = PoolMetrics()


def _on_checkout(
    dbapi_conn: object, connection_record: object, connection_proxy: object
) -> None:
    del dbapi_conn, connection_proxy
    pool_metrics.checkouts += 1
    pool_metrics._checked_out += 1
    pool_metrics.peak_checked_out = max(pool_metrics.peak_checked_out, pool_metrics._checked_out)
    info = getattr(connection_record, "info", None)
    if isinstance(info, dict):
        info["exp004_checkout_at"] = time.perf_counter()


def _on_checkin(dbapi_conn: object, connection_record: object) -> None:
    del dbapi_conn
    pool_metrics.checkins += 1
    pool_metrics._checked_out = max(0, pool_metrics._checked_out - 1)
    info = getattr(connection_record, "info", None)
    if isinstance(info, dict):
        started = info.pop("exp004_checkout_at", None)
        if isinstance(started, float):
            pool_metrics.record_hold(time.perf_counter() - started)


event.listen(Pool, "checkout", _on_checkout)
event.listen(Pool, "checkin", _on_checkin)


def _install_checkout_wait_probe() -> None:
    """Wrap QueuePool._do_get to approximate acquisition wait (lab overhead)."""
    pool = engine.pool
    if getattr(pool, "_exp004_wait_probed", False):
        return
    original = pool._do_get

    def _timed_do_get() -> object:
        started = time.perf_counter()
        try:
            return original()
        except Exception as exc:
            if "Timeout" in type(exc).__name__:
                pool_metrics.pool_timeouts += 1
            pool_metrics.acquisition_failures += 1
            raise
        finally:
            pool_metrics.record_wait(time.perf_counter() - started)

    pool._do_get = _timed_do_get  # type: ignore[method-assign, assignment]
    pool._exp004_wait_probed = True  # type: ignore[attr-defined]


_install_checkout_wait_probe()


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session
