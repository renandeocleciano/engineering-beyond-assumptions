"""Process lifecycle for API, relay, and consumer workers."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from experiments.experiment_005.lifecycle import (
    ManagedProcess,
    assert_port_available,
    choose_available_port,
    port_owner_pid,
    start_api,
    start_provider,
    stop_process,
    wait_healthy,
)

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class WorkerProcess:
    name: str
    pid: int
    process: subprocess.Popen[str]
    log_path: Path
    started_at: float
    env: dict[str, str]


def start_worker(
    *,
    name: str,
    module: str,
    env: Mapping[str, str],
    log_dir: Path,
    run_id: str,
    extra_args: list[str] | None = None,
) -> WorkerProcess:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{name}-{run_id}.log"
    merged = os.environ.copy()
    merged.update(dict(env))
    merged.setdefault("PYTHONUNBUFFERED", "1")
    cmd = [sys.executable, "-m", module, *(extra_args or [])]
    log_handle = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        cmd,
        cwd=str(ROOT),
        env=merged,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return WorkerProcess(
        name=name,
        pid=process.pid,
        process=process,
        log_path=log_path,
        started_at=time.time(),
        env=dict(env),
    )


def start_relay(
    *,
    env: Mapping[str, str],
    log_dir: Path,
    run_id: str,
    owner: str,
) -> WorkerProcess:
    return start_worker(
        name=f"relay-{owner}",
        module="experiments.experiment_006.relay",
        env=env,
        log_dir=log_dir,
        run_id=run_id,
        extra_args=["--owner", owner, "--idle-ms", "50"],
    )


def start_consumer(
    *,
    env: Mapping[str, str],
    log_dir: Path,
    run_id: str,
    owner: str,
) -> WorkerProcess:
    merged = dict(env)
    merged["CONSUMER_OWNER"] = owner
    return start_worker(
        name=f"consumer-{owner}",
        module="consumer.main",
        env=merged,
        log_dir=log_dir,
        run_id=run_id,
    )


def stop_worker(worker: WorkerProcess, *, timeout_s: float = 5.0) -> dict[str, Any]:
    proc = worker.process
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
    return {
        "name": worker.name,
        "pid": worker.pid,
        "exit_code": proc.returncode,
        "log_path": str(worker.log_path),
    }


def kill_owned_worker(worker: WorkerProcess) -> dict[str, Any]:
    """Hard-kill only a process started by this orchestrator."""
    proc = worker.process
    if proc.poll() is None:
        os.kill(worker.pid, signal.SIGKILL)
        proc.wait(timeout=5)
    return {
        "name": worker.name,
        "pid": worker.pid,
        "exit_code": proc.returncode,
        "killed": True,
        "log_path": str(worker.log_path),
    }


def wait_worker_exit(worker: WorkerProcess, *, timeout_s: float = 10.0) -> int:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        code = worker.process.poll()
        if code is not None:
            return code
        time.sleep(0.05)
    raise TimeoutError(f"worker {worker.name} pid={worker.pid} did not exit")


__all__ = [
    "ManagedProcess",
    "WorkerProcess",
    "assert_port_available",
    "choose_available_port",
    "httpx",
    "kill_owned_worker",
    "port_owner_pid",
    "start_api",
    "start_consumer",
    "start_provider",
    "start_relay",
    "stop_process",
    "stop_worker",
    "wait_healthy",
    "wait_worker_exit",
]
