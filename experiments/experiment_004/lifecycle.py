"""Cold-start process lifecycle for Experiment 004 benchmark cells.

Each independent cell/repetition owns a dedicated API subprocess. Ports that
belong to unrelated processes are refused. Cleanup always runs.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class ManagedApi:
    port: int
    pid: int
    process: subprocess.Popen[str]
    base_url: str
    env: dict[str, str]
    started_at: float
    log_path: Path


def port_owner_pid(port: int) -> int | None:
    """Return PID listening on TCP port, or None if free. macOS/Linux best-effort."""
    try:
        out = subprocess.check_output(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    if not out:
        return None
    # lsof may return multiple lines; take the first.
    first = out.splitlines()[0].strip()
    return int(first) if first.isdigit() else None


def assert_port_available(port: int) -> None:
    owner = port_owner_pid(port)
    if owner is not None:
        raise RuntimeError(
            f"port {port} is already owned by pid {owner}; refusing to reuse or kill it"
        )
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError as exc:
            raise RuntimeError(f"port {port} cannot be bound: {exc}") from exc


def choose_available_port(preferred: int, *, candidates: range | None = None) -> int:
    span = candidates or range(preferred, preferred + 40)
    for port in span:
        try:
            assert_port_available(port)
            return port
        except RuntimeError:
            continue
    raise RuntimeError(f"no available port near {preferred}")


def start_api(
    *,
    port: int,
    env: Mapping[str, str],
    log_dir: Path,
    run_id: str,
) -> ManagedApi:
    assert_port_available(port)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"api-{run_id}-p{port}.log"
    merged = os.environ.copy()
    merged.update(dict(env))
    merged.setdefault("PYTHONUNBUFFERED", "1")
    log_handle = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            "1",
        ],
        cwd=str(ROOT),
        env=merged,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return ManagedApi(
        port=port,
        pid=process.pid,
        process=process,
        base_url=f"http://127.0.0.1:{port}",
        env=dict(env),
        started_at=time.time(),
        log_path=log_path,
    )


def wait_healthy(base_url: str, *, timeout_s: float = 30.0) -> dict[str, Any]:
    deadline = time.time() + timeout_s
    last_error = "not attempted"
    while time.time() < deadline:
        try:
            with httpx.Client(base_url=base_url, timeout=2.0) as client:
                health = client.get("/health")
                if health.status_code != 200:
                    last_error = f"health status {health.status_code}"
                    time.sleep(0.2)
                    continue
                metrics = client.get("/lab/experiment-004/metrics")
                if metrics.status_code == 404:
                    last_error = "lab metrics 404 (EXPERIMENT_004_LAB disabled?)"
                    time.sleep(0.2)
                    continue
                metrics.raise_for_status()
                payload = metrics.json()
                assert isinstance(payload, dict)
                return payload
        except Exception as exc:  # noqa: BLE001 - surface last error on timeout
            last_error = str(exc)
            time.sleep(0.2)
    raise RuntimeError(f"API at {base_url} did not become healthy: {last_error}")


def stop_api(managed: ManagedApi, *, grace_s: float = 5.0) -> dict[str, Any]:
    """Terminate the tracked PID only. Never kill by port alone."""
    proc = managed.process
    exit_status: int | None = proc.poll()
    unresolved = False
    if exit_status is None:
        try:
            os.kill(managed.pid, signal.SIGTERM)
        except ProcessLookupError:
            exit_status = proc.poll()
        else:
            try:
                exit_status = proc.wait(timeout=grace_s)
            except subprocess.TimeoutExpired:
                unresolved = True
                try:
                    os.kill(managed.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    exit_status = proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    exit_status = None
    still = port_owner_pid(managed.port)
    return {
        "pid": managed.pid,
        "port": managed.port,
        "exit_status": exit_status,
        "forced_kill": unresolved,
        "port_still_owned_by": still,
        "log_path": str(managed.log_path),
        "uptime_s": round(time.time() - managed.started_at, 3),
    }
