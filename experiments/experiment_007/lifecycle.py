"""Process lifecycle for Exp007 downstream + consumer workers."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from experiments.experiment_005.lifecycle import (
    ManagedProcess,
    assert_port_available,
    choose_available_port,
    start_api,
    start_provider,
    stop_process,
    wait_healthy,
)
from experiments.experiment_006.lifecycle import (
    WorkerProcess,
    kill_owned_worker,
    start_relay,
    start_worker,
    stop_worker,
    wait_worker_exit,
)

ROOT = Path(__file__).resolve().parents[2]


def start_downstream(
    *,
    env: Mapping[str, str],
    log_dir: Path,
    run_id: str,
    port: int | None = None,
) -> ManagedProcess:
    chosen = port or choose_available_port(8002, candidates=range(8002, 8040))
    assert_port_available(chosen)
    merged = dict(env)
    merged.setdefault("DOWNSTREAM_LAB", "true")
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"downstream-{run_id}-p{chosen}.log"
    import subprocess
    import sys

    process_env = os.environ.copy()
    process_env.update(merged)
    process_env.setdefault("PYTHONUNBUFFERED", "1")
    log_handle = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "downstream.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(chosen),
            "--workers",
            "1",
        ],
        cwd=str(ROOT),
        env=process_env,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return ManagedProcess(
        name="downstream",
        port=chosen,
        pid=process.pid,
        process=process,
        base_url=f"http://127.0.0.1:{chosen}",
        env=merged,
        started_at=__import__("time").time(),
        log_path=log_path,
    )


def start_exp007_consumer(
    *,
    env: Mapping[str, str],
    log_dir: Path,
    run_id: str,
    owner: str,
) -> WorkerProcess:
    merged = dict(env)
    merged["CONSUMER_OWNER"] = owner
    merged["CONSUMER_PIPELINE"] = "downstream"
    return start_worker(
        name=f"consumer007-{owner}",
        module="experiments.experiment_007.worker",
        env=merged,
        log_dir=log_dir,
        run_id=run_id,
    )


def set_downstream_phase(base_url: str, **payload: Any) -> dict[str, Any]:
    import httpx

    response = httpx.post(f"{base_url.rstrip('/')}/downstream/lab/phase", json=payload, timeout=5.0)
    response.raise_for_status()
    body: dict[str, Any] = response.json()
    return body


def reset_downstream_metrics(base_url: str) -> None:
    import httpx

    httpx.post(f"{base_url.rstrip('/')}/downstream/lab/reset", timeout=5.0)


def fetch_downstream_metrics(base_url: str) -> dict[str, Any]:
    import httpx

    response = httpx.get(f"{base_url.rstrip('/')}/downstream/metrics", timeout=5.0)
    response.raise_for_status()
    body: dict[str, Any] = response.json()
    return body


__all__ = [
    "ManagedProcess",
    "WorkerProcess",
    "assert_port_available",
    "choose_available_port",
    "fetch_downstream_metrics",
    "kill_owned_worker",
    "reset_downstream_metrics",
    "set_downstream_phase",
    "start_api",
    "start_downstream",
    "start_exp007_consumer",
    "start_provider",
    "start_relay",
    "stop_process",
    "stop_worker",
    "wait_healthy",
    "wait_worker_exit",
]
