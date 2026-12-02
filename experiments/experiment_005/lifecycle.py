"""Process lifecycle for Transaction API + independent provider simulator."""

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
class ManagedProcess:
    name: str
    port: int
    pid: int
    process: subprocess.Popen[str]
    base_url: str
    env: dict[str, str]
    started_at: float
    log_path: Path


def port_owner_pid(port: int) -> int | None:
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


def _start(
    *,
    name: str,
    module: str,
    port: int,
    env: Mapping[str, str],
    log_dir: Path,
    run_id: str,
) -> ManagedProcess:
    assert_port_available(port)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{name}-{run_id}-p{port}.log"
    merged = os.environ.copy()
    merged.update(dict(env))
    merged.setdefault("PYTHONUNBUFFERED", "1")
    log_handle = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            module,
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
    return ManagedProcess(
        name=name,
        port=port,
        pid=process.pid,
        process=process,
        base_url=f"http://127.0.0.1:{port}",
        env=dict(env),
        started_at=time.time(),
        log_path=log_path,
    )


def start_provider(
    *,
    port: int,
    env: Mapping[str, str],
    log_dir: Path,
    run_id: str,
) -> ManagedProcess:
    return _start(
        name="provider",
        module="provider.main:app",
        port=port,
        env=env,
        log_dir=log_dir,
        run_id=run_id,
    )


def start_api(
    *,
    port: int,
    env: Mapping[str, str],
    log_dir: Path,
    run_id: str,
) -> ManagedProcess:
    return _start(
        name="api",
        module="app.main:app",
        port=port,
        env=env,
        log_dir=log_dir,
        run_id=run_id,
    )


def wait_healthy(base_url: str, *, path: str, timeout_s: float = 20.0) -> None:
    deadline = time.time() + timeout_s
    last_error: str | None = None
    while time.time() < deadline:
        try:
            with httpx.Client(timeout=0.5) as client:
                response = client.get(f"{base_url}{path}")
            if response.status_code == 200:
                return
            last_error = f"status={response.status_code}"
        except httpx.HTTPError as exc:
            last_error = type(exc).__name__
        time.sleep(0.05)
    raise RuntimeError(f"health check failed for {base_url}{path}: {last_error}")


def stop_process(managed: ManagedProcess, *, grace_s: float = 3.0) -> dict[str, Any]:
    """Stop only the process we started. Never kill unrelated PIDs."""
    info: dict[str, Any] = {
        "name": managed.name,
        "pid": managed.pid,
        "port": managed.port,
        "log_path": str(managed.log_path),
    }
    process = managed.process
    if process.poll() is not None:
        info["exit_code"] = process.returncode
        info["already_exited"] = True
        return info
    process.send_signal(signal.SIGTERM)
    try:
        process.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2.0)
    info["exit_code"] = process.returncode
    info["already_exited"] = False
    return info
