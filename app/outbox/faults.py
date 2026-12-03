"""Laboratory-only crash barriers for Experiment 006.

Primary crash scenarios terminate the process with ``os._exit`` so recovery
paths observe a real process death, not a caught unit-test exception.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Settings

logger = logging.getLogger(__name__)

CRASH_EXIT_CODE = 77

CHECKPOINT_POINTS = frozenset(
    {
        "AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH",
        "AFTER_OUTBOX_COMMIT",
        "BEFORE_BROKER_PUBLISH",
        "AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE",
        "AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK",
        "DURING_CONSUMER_PROCESSING",
    }
)


def checkpoint_dir(run_id: str | None = None) -> Path:
    rid = run_id or Settings().experiment_006_run_id or "default"
    path = Path(os.environ.get("EXPERIMENT_006_CHECKPOINT_DIR", "/tmp/eba-exp006")) / rid
    path.mkdir(parents=True, exist_ok=True)
    return path


def record_checkpoint(
    point: str,
    *,
    event_id: str | None = None,
    detail: dict[str, Any] | None = None,
    run_id: str | None = None,
) -> Path:
    payload = {
        "point": point,
        "event_id": event_id,
        "pid": os.getpid(),
        "recorded_at": datetime.now(UTC).isoformat(),
        "detail": detail or {},
    }
    path = checkpoint_dir(run_id) / f"{point}.json"
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    logger.info("exp006_checkpoint point=%s event_id=%s pid=%s", point, event_id, os.getpid())
    return path


def maybe_lab_crash(
    point: str,
    *,
    event_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """Hard-exit when laboratory crash barrier matches."""
    settings = Settings()
    if not settings.experiment_006_lab:
        return
    configured = (settings.experiment_006_crash_after or "").strip()
    if not configured or configured != point:
        return
    target = (settings.experiment_006_crash_event_id or "").strip()
    if target and event_id and target != event_id:
        return
    record_checkpoint(
        point,
        event_id=event_id,
        detail={**(detail or {}), "crash": True},
        run_id=settings.experiment_006_run_id or None,
    )
    logger.error("exp006_lab_crash point=%s event_id=%s", point, event_id)
    os._exit(CRASH_EXIT_CODE)


def raise_lab_exception(point: str, *, event_id: str | None = None) -> None:
    """Raise instead of process exit — for in-process unit/integration tests."""
    settings = Settings()
    if not settings.experiment_006_lab:
        return
    configured = (settings.experiment_006_crash_after or "").strip()
    if not configured or configured != point:
        return
    target = (settings.experiment_006_crash_event_id or "").strip()
    if target and event_id and target != event_id:
        return
    record_checkpoint(point, event_id=event_id, detail={"exception": True})
    raise RuntimeError(f"lab crash {point}")
