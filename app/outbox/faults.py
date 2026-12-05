"""Laboratory-only crash barriers for Experiments 006–007."""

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
        "DOWNSTREAM_BEFORE_COMMIT",
        "DOWNSTREAM_AFTER_COMMIT_BEFORE_RESPONSE",
        "CONSUMER_AFTER_RETRY_SCHEDULE_COMMIT",
        "CONSUMER_AFTER_EFFECT_BEFORE_ACK",
        "BREAKER_BEFORE_OPEN_TRANSITION",
        "BREAKER_BEFORE_HALF_OPEN_PROBE",
        "BREAKER_AFTER_SUCCESSFUL_PROBE",
        "REPLAY_AFTER_CLAIM_BEFORE_DISPATCH",
        "REPLAY_AFTER_DISPATCH_BEFORE_RESULT",
        "REPLAY_AFTER_COMMIT_BEFORE_ACK",
    }
)


def checkpoint_dir(run_id: str | None = None) -> Path:
    settings = Settings()
    rid = (
        run_id
        or settings.experiment_007_run_id
        or settings.experiment_006_run_id
        or "default"
    )
    # Prefer the active experiment's checkpoint root. Do not let a stale
    # EXPERIMENT_007_CHECKPOINT_DIR divert Exp006 lookups in the parent process.
    if settings.experiment_007_lab:
        base = os.environ.get("EXPERIMENT_007_CHECKPOINT_DIR", "/tmp/eba-exp007")
    else:
        base = os.environ.get("EXPERIMENT_006_CHECKPOINT_DIR", "/tmp/eba-exp006")
    path = Path(base) / rid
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
    logger.info("lab_checkpoint point=%s event_id=%s pid=%s", point, event_id, os.getpid())
    return path


def _crash_config() -> tuple[bool, str, str, str]:
    settings = Settings()
    if settings.experiment_007_lab and (settings.experiment_007_crash_after or "").strip():
        return (
            True,
            settings.experiment_007_crash_after.strip(),
            (settings.experiment_007_crash_event_id or "").strip(),
            settings.experiment_007_run_id or "",
        )
    if settings.experiment_006_lab and (settings.experiment_006_crash_after or "").strip():
        return (
            True,
            settings.experiment_006_crash_after.strip(),
            (settings.experiment_006_crash_event_id or "").strip(),
            settings.experiment_006_run_id or "",
        )
    return False, "", "", ""


def maybe_lab_crash(
    point: str,
    *,
    event_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    enabled, configured, target, run_id = _crash_config()
    if not enabled or configured != point:
        return
    if target and event_id and target != event_id:
        return
    record_checkpoint(
        point,
        event_id=event_id,
        detail={**(detail or {}), "crash": True},
        run_id=run_id or None,
    )
    logger.error("lab_crash point=%s event_id=%s", point, event_id)
    os._exit(CRASH_EXIT_CODE)


def raise_lab_exception(point: str, *, event_id: str | None = None) -> None:
    enabled, configured, target, _run_id = _crash_config()
    if not enabled or configured != point:
        return
    if target and event_id and target != event_id:
        return
    record_checkpoint(point, event_id=event_id, detail={"exception": True})
    raise RuntimeError(f"lab crash {point}")
