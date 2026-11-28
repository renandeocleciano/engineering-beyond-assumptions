"""Laboratory-only latency injection for Experiment 004.

Disabled unless EXPERIMENT_004_LAB is enabled. Never controlled by client input.

Latency modes
-------------
- ``off``: no delay.
- ``before_db``: sleep before opening a Session (no pool connection).
- ``session_created_before_checkout``: sleep after ``Session()`` but before any
  SQL / ``connection()``. SQLAlchemy does **not** check out a DBAPI connection
  here. This preserves the original (misnamed) pilot behavior for comparison.
- ``holding_connection``: force ``session.connection()`` then sleep so a pooled
  physical connection is held for the injected duration.
"""

from __future__ import annotations

import time
from typing import Literal

from sqlalchemy.orm import Session

from app.config import Settings

LatencyMode = Literal[
    "off",
    "before_db",
    "session_created_before_checkout",
    "holding_connection",
]


def inject_before_db() -> None:
    _sleep_if("before_db")


def inject_session_created_before_checkout() -> None:
    """Legacy pilot behavior: sleep with a Session object but no checkout."""
    _sleep_if("session_created_before_checkout")


def inject_holding_connection(session: Session) -> None:
    """Hold a checked-out pool connection for the configured delay."""
    settings = Settings()
    if not settings.experiment_004_lab:
        return
    if settings.experiment_004_latency_mode != "holding_connection":
        return
    delay_ms = settings.experiment_004_latency_ms
    if delay_ms <= 0:
        return
    # Eager checkout: creating a Session alone does not acquire a pool connection.
    session.connection()
    time.sleep(delay_ms / 1000.0)


def _sleep_if(mode: LatencyMode) -> None:
    settings = Settings()
    if not settings.experiment_004_lab:
        return
    if settings.experiment_004_latency_mode != mode:
        return
    delay_ms = settings.experiment_004_latency_ms
    if delay_ms <= 0:
        return
    time.sleep(delay_ms / 1000.0)
