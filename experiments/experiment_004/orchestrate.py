"""Cold-start orchestrator for Experiment 004 corrected matrix.

Starts a fresh API process per cell/repetition, truncates the laboratory
database (guarded), runs the measured workload, drains, reconciles, and stops
the tracked PID.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine

from app.config import Settings
from app.laboratory import require_laboratory_database_url, truncate_financial_tables
from experiments.experiment_004.benchmark import build_arg_parser, run_cell
from experiments.experiment_004.lifecycle import (
    choose_available_port,
    start_api,
    stop_api,
    wait_healthy,
)


@dataclass(frozen=True)
class CellSpec:
    name: str
    strategy: str  # A..E label
    retry_policy: str
    admission: str
    max_inflight: int
    offered_rps: float
    attempt_timeout_s: float
    duration_s: float = 5.0
    warmup_s: float = 1.0
    recovery_s: float = 1.0
    drain_timeout_s: float = 8.0


def default_matrix(*, hold_ms: float, pool_capacity_ops: float) -> list[CellSpec]:
    """Focused matrix after capacity calibration.

    Below / near / over capacity relative to theoretical pool hold limit.
    """
    below = max(5.0, round(pool_capacity_ops * 0.4, 1))
    near = max(8.0, round(pool_capacity_ops * 0.85, 1))
    over = max(15.0, round(pool_capacity_ops * 2.0, 1))
    timeout = max(0.25, (hold_ms / 1000.0) * 1.5)
    cells: list[CellSpec] = []
    for load_name, rps in (("below", below), ("near", near), ("over", over)):
        cells.extend(
            [
                CellSpec(
                    name=f"{load_name}-A-none-off",
                    strategy="A",
                    retry_policy="none",
                    admission="off",
                    max_inflight=8,
                    offered_rps=rps,
                    attempt_timeout_s=timeout,
                ),
                CellSpec(
                    name=f"{load_name}-B-immediate-off",
                    strategy="B",
                    retry_policy="immediate",
                    admission="off",
                    max_inflight=8,
                    offered_rps=rps,
                    attempt_timeout_s=timeout,
                ),
                CellSpec(
                    name=f"{load_name}-C-full_jitter-off",
                    strategy="C",
                    retry_policy="full_jitter",
                    admission="off",
                    max_inflight=8,
                    offered_rps=rps,
                    attempt_timeout_s=timeout,
                ),
                CellSpec(
                    name=f"{load_name}-D-none-bounded",
                    strategy="D",
                    retry_policy="none",
                    admission="bounded",
                    max_inflight=4,
                    offered_rps=rps,
                    attempt_timeout_s=timeout,
                ),
                CellSpec(
                    name=f"{load_name}-E-full_jitter-bounded",
                    strategy="E",
                    retry_policy="full_jitter",
                    admission="bounded",
                    max_inflight=4,
                    offered_rps=rps,
                    attempt_timeout_s=timeout,
                ),
            ]
        )
    return cells


def _api_env(
    *,
    database_url: str,
    admission: str,
    max_inflight: int,
    latency_mode: str,
    latency_ms: float,
    pool_size: int,
    max_overflow: int,
    pool_timeout: float,
) -> dict[str, str]:
    return {
        "DATABASE_URL": database_url,
        "EXPERIMENT_004_LAB": "true",
        "EXPERIMENT_004_ADMISSION": admission,
        "EXPERIMENT_004_MAX_INFLIGHT": str(max_inflight),
        "EXPERIMENT_004_QUEUE_WAIT_MS": "50",
        "EXPERIMENT_004_LATENCY_MODE": latency_mode,
        "EXPERIMENT_004_LATENCY_MS": str(latency_ms),
        "DB_POOL_SIZE": str(pool_size),
        "DB_MAX_OVERFLOW": str(max_overflow),
        "DB_POOL_TIMEOUT": str(pool_timeout),
    }


def run_isolated_cell(
    cell: CellSpec,
    *,
    output: Path,
    repetition: int,
    preferred_port: int,
    latency_mode: str,
    latency_ms: float,
    pool_size: int,
    max_overflow: int,
    pool_timeout: float,
    seed: int,
    log_dir: Path,
) -> dict[str, Any]:
    require_laboratory_database_url()
    settings = Settings()
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    truncate_financial_tables(engine)

    port = choose_available_port(preferred_port)
    run_id = f"{cell.name}-r{repetition}-{uuid.uuid4().hex[:8]}"
    env = _api_env(
        database_url=settings.database_url,
        admission=cell.admission,
        max_inflight=cell.max_inflight,
        latency_mode=latency_mode,
        latency_ms=latency_ms,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=pool_timeout,
    )
    managed = start_api(port=port, env=env, log_dir=log_dir, run_id=run_id)
    payload: dict[str, Any] | None = None
    # Mirror API env in the parent so Settings() in result JSON matches the cell.
    previous_env = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    try:
        config_snapshot = wait_healthy(managed.base_url, timeout_s=45.0)
        parser = build_arg_parser()
        ns = parser.parse_args(
            [
                "--base-url",
                managed.base_url,
                "--scenario",
                f"corrected-{cell.name}",
                "--workload",
                "independent",
                "--offered-rps",
                str(cell.offered_rps),
                "--warmup-s",
                str(cell.warmup_s),
                "--duration-s",
                str(cell.duration_s),
                "--recovery-s",
                str(cell.recovery_s),
                "--drain-timeout-s",
                str(cell.drain_timeout_s),
                "--attempt-timeout-s",
                str(cell.attempt_timeout_s),
                "--retry-policy",
                cell.retry_policy,
                "--admission-strategy",
                cell.admission,
                "--seed",
                str(seed + repetition),
                "--repetition",
                str(repetition),
                "--run-id",
                run_id,
                "--output",
                str(output),
            ]
        )
        ns.api_process_meta = {
            "pid": managed.pid,
            "port": managed.port,
            "log_path": str(managed.log_path),
            "config_at_start": config_snapshot.get("config"),
        }
        # Truncate already done; do not truncate again mid-flight.
        ns.truncate_before = False
        payload = asyncio.run(run_cell(ns))
        payload["repetition"] = repetition
        payload["cell_name"] = cell.name
        payload["strategy_label"] = cell.strategy
        payload["matrix"] = {
            "latency_mode": latency_mode,
            "latency_ms": latency_ms,
            "pool_size": pool_size,
            "max_overflow": max_overflow,
            "theoretical_hold_ops_per_s": round(
                (pool_size + max_overflow) / max(latency_ms / 1000.0, 1e-9), 3
            ),
        }
    finally:
        stop_meta = stop_api(managed)
        for key, value in previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    if payload is None:
        raise RuntimeError(f"cell {cell.name} failed before producing a payload")
    payload["api_process_stop"] = stop_meta
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--preferred-port", type=int, default=8010)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--latency-ms", type=float, default=100.0)
    parser.add_argument("--latency-mode", default="holding_connection")
    parser.add_argument("--pool-size", type=int, default=5)
    parser.add_argument("--max-overflow", type=int, default=5)
    parser.add_argument("--pool-timeout", type=float, default=2.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--pilot-only",
        action="store_true",
        help="Run a tiny below-capacity pilot (strategy A/B/D, 1 rep) before full matrix.",
    )
    parser.add_argument(
        "--strategies",
        default="A,B,C,D,E",
        help="Comma subset of strategy labels to run.",
    )
    parser.add_argument(
        "--loads",
        default="below,near,over",
        help="Comma subset of load bands: below,near,over.",
    )
    args = parser.parse_args(argv)

    pool_cap = (args.pool_size + args.max_overflow) / max(args.latency_ms / 1000.0, 1e-9)
    wanted_strategies = {s.strip() for s in args.strategies.split(",") if s.strip()}
    wanted_loads = {s.strip() for s in args.loads.split(",") if s.strip()}

    if args.pilot_only:
        cells = [
            CellSpec(
                name="pilot-A-none-off",
                strategy="A",
                retry_policy="none",
                admission="off",
                max_inflight=8,
                offered_rps=max(5.0, round(pool_cap * 0.3, 1)),
                attempt_timeout_s=max(0.25, (args.latency_ms / 1000.0) * 1.5),
                duration_s=3.0,
                warmup_s=0.5,
            ),
            CellSpec(
                name="pilot-B-immediate-off",
                strategy="B",
                retry_policy="immediate",
                admission="off",
                max_inflight=8,
                offered_rps=max(5.0, round(pool_cap * 0.3, 1)),
                attempt_timeout_s=max(0.25, (args.latency_ms / 1000.0) * 1.5),
                duration_s=3.0,
                warmup_s=0.5,
            ),
            CellSpec(
                name="pilot-D-none-bounded",
                strategy="D",
                retry_policy="none",
                admission="bounded",
                max_inflight=4,
                offered_rps=max(5.0, round(pool_cap * 0.3, 1)),
                attempt_timeout_s=max(0.25, (args.latency_ms / 1000.0) * 1.5),
                duration_s=3.0,
                warmup_s=0.5,
            ),
        ]
        reps = 1
    else:
        cells = [
            c
            for c in default_matrix(hold_ms=args.latency_ms, pool_capacity_ops=pool_cap)
            if c.strategy in wanted_strategies and c.name.split("-", 1)[0] in wanted_loads
        ]
        reps = args.repetitions

    args.output_dir.mkdir(parents=True, exist_ok=True)
    log_dir = args.output_dir / "logs"
    summary: list[dict[str, Any]] = []
    failures = 0

    print(
        json.dumps(
            {
                "theoretical_hold_ops_per_s": round(pool_cap, 3),
                "cells": len(cells),
                "repetitions": reps,
                "latency_mode": args.latency_mode,
                "latency_ms": args.latency_ms,
            },
            indent=2,
        )
    )

    for cell in cells:
        for rep in range(1, reps + 1):
            out = args.output_dir / f"{cell.name}-r{rep}.json"
            print(f"RUN {cell.name} rep={rep} -> {out}")
            try:
                payload = run_isolated_cell(
                    cell,
                    output=out,
                    repetition=rep,
                    preferred_port=args.preferred_port,
                    latency_mode=args.latency_mode,
                    latency_ms=args.latency_ms,
                    pool_size=args.pool_size,
                    max_overflow=args.max_overflow,
                    pool_timeout=args.pool_timeout,
                    seed=args.seed,
                    log_dir=log_dir,
                )
                row = {
                    "file": str(out),
                    "cell": cell.name,
                    "strategy": cell.strategy,
                    "rep": rep,
                    "completed": payload["logical_operations"]["completed"],
                    "attempts": payload["attempts"]["total_attempts"],
                    "server_commits": payload["database"]["cell"][
                        "distinct_committed_transfer_ids"
                    ],
                    "quiescent": payload["recovery"]["quiescent"],
                    "violations": payload["financial_invariants"]["violations"],
                    "duplicates": payload["database"]["duplicate_transfer_effects"],
                    "p99_http_wall_ms": payload["attempts"]["http_wall_latency_ms"]["p99"],
                    "exit_status": payload.get("api_process_stop", {}).get("exit_status"),
                }
                summary.append(row)
                print(json.dumps(row))
                if row["violations"] or row["duplicates"]:
                    failures += 1
            except Exception as exc:  # noqa: BLE001
                failures += 1
                err = {"cell": cell.name, "rep": rep, "error": str(exc)}
                summary.append(err)
                print(json.dumps(err), file=sys.stderr)

    (args.output_dir / "matrix-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
