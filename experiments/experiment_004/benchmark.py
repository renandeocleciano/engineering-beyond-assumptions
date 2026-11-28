"""Experiment 004 HTTP overload / retry / admission benchmark runner.

Supports:
- Externally started API (``--base-url``), or
- Cold-start orchestration via ``orchestrate.py`` which owns process lifecycle.

Per-cell financial accounting uses run-scoped idempotency key prefixes and does
not treat global table counts as belonging to the current cell.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import create_engine, text

from app.config import Settings
from app.laboratory import require_laboratory_database_url, truncate_financial_tables
from app.ledger.reconcile import invariant_report, violations
from experiments.experiment_004.generator import (
    GeneratorConfig,
    build_http_client,
    fetch_lab_metrics,
    run_open_loop,
)
from experiments.experiment_004.metrics import offered_vs_achieved
from experiments.experiment_004.retries import POLICIES
from experiments.experiment_004.workloads import (
    setup_independent,
    setup_mixed,
    setup_shared_source,
)


def _git_meta() -> tuple[str, bool]:
    root = Path(__file__).resolve().parents[2]
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    dirty = bool(
        subprocess.check_output(["git", "status", "--porcelain"], cwd=root, text=True).strip()
    )
    return sha, dirty


def _pg_activity(engine: Any) -> dict[str, int | None]:
    with engine.connect() as conn:
        active = conn.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND state = 'active'"
            )
        )
        idle_in_tx = conn.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND state = 'idle in transaction'"
            )
        )
        waiting = conn.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
        )
    return {
        "active_sessions": int(active or 0),
        "idle_in_transaction_sessions": int(idle_in_tx or 0),
        "lock_wait_sessions": int(waiting or 0),
    }


def _cell_accounting(engine: Any, *, run_id: str) -> dict[str, Any]:
    """Attribute commits by measured idempotency key prefix for this run."""
    prefix = f"e4-{run_id}-m-%"
    with engine.connect() as conn:
        record_rows = conn.execute(
            text(
                "SELECT idempotency_key, transfer_id FROM idempotency_records "
                "WHERE idempotency_key LIKE :prefix AND transfer_id IS NOT NULL"
            ),
            {"prefix": prefix},
        ).mappings().all()
        keys = [str(row["idempotency_key"]) for row in record_rows]
        transfer_ids = {str(row["transfer_id"]) for row in record_rows if row["transfer_id"]}
        transfer_count = len(transfer_ids)
        # Duplicate financial effects: more than one transfer_id for same key.
        dup_keys = conn.scalar(
            text(
                "SELECT count(*) FROM ("
                "  SELECT idempotency_key FROM idempotency_records "
                "  WHERE idempotency_key LIKE :prefix AND transfer_id IS NOT NULL "
                "  GROUP BY idempotency_key HAVING count(DISTINCT transfer_id) > 1"
                ") t"
            ),
            {"prefix": prefix},
        )
        # Keys with multiple completed records (should be impossible with unique key).
        multi_records = conn.scalar(
            text(
                "SELECT count(*) FROM ("
                "  SELECT idempotency_key FROM idempotency_records "
                "  WHERE idempotency_key LIKE :prefix "
                "  GROUP BY idempotency_key HAVING count(*) > 1"
                ") t"
            ),
            {"prefix": prefix},
        )
    return {
        "run_id": run_id,
        "idempotency_key_prefix": f"e4-{run_id}-m-",
        "committed_idempotency_records": len(keys),
        "distinct_committed_transfer_ids": transfer_count,
        "duplicate_key_transfer_id_groups": int(dup_keys or 0),
        "duplicate_idempotency_record_groups": int(multi_records or 0),
        "committed_transfer_ids_sample": sorted(transfer_ids)[:20],
    }


async def _drain(client: httpx.AsyncClient, *, timeout_s: float) -> dict[str, Any]:
    """Wait until admission inflight=0 and pool checked_out=0, or timeout.

    Quiescence requires a stable zero reading across consecutive samples so a
    transient checkout during metrics collection is not mistaken for load.
    """
    started = time.perf_counter()
    last: dict[str, Any] | None = None
    samples: list[dict[str, Any]] = []
    stable_zeros = 0
    while time.perf_counter() - started < timeout_s:
        last = await fetch_lab_metrics(client)
        if last is None:
            await asyncio.sleep(min(0.2, timeout_s))
            break
        admission_obj = last.get("admission")
        pool_obj = last.get("pool")
        admission: dict[str, Any] = admission_obj if isinstance(admission_obj, dict) else {}
        pool: dict[str, Any] = pool_obj if isinstance(pool_obj, dict) else {}
        inflight = int(admission.get("inflight", 0) or 0)
        checked_out = int(pool.get("checked_out", 0) or 0)
        samples.append(
            {
                "t_s": round(time.perf_counter() - started, 3),
                "inflight": inflight,
                "checked_out": checked_out,
            }
        )
        if inflight == 0 and checked_out == 0:
            stable_zeros += 1
            if stable_zeros >= 2:
                break
        else:
            stable_zeros = 0
        await asyncio.sleep(0.05)
    quiescent = False
    remaining: dict[str, Any] = {"admission_inflight": None, "pool_checked_out": None}
    recovery_time_s: float | None = None
    if last is not None:
        admission_obj = last.get("admission")
        pool_obj = last.get("pool")
        admission = admission_obj if isinstance(admission_obj, dict) else {}
        pool = pool_obj if isinstance(pool_obj, dict) else {}
        # Do not use ``x or 1`` — zero is a valid quiescent reading.
        inflight = int(admission["inflight"]) if "inflight" in admission else 1
        checked_out = int(pool["checked_out"]) if "checked_out" in pool else 1
        remaining = {"admission_inflight": inflight, "pool_checked_out": checked_out}
        quiescent = inflight == 0 and checked_out == 0 and stable_zeros >= 2
        if quiescent and samples:
            recovery_time_s = samples[-1]["t_s"]
    return {
        "drain_waited_s": round(time.perf_counter() - started, 3),
        "final_lab_metrics": last,
        "quiescent": quiescent,
        "recovery_time_s": recovery_time_s,
        "remaining_work": remaining,
        "drain_samples": samples[-20:],
    }


async def run_cell(args: argparse.Namespace) -> dict[str, Any]:
    require_laboratory_database_url()
    sha, dirty = _git_meta()
    settings = Settings()
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    policy = POLICIES[args.retry_policy]
    run_id = getattr(args, "run_id", None) or uuid.uuid4().hex[:12]

    if getattr(args, "truncate_before", False):
        truncate_financial_tables(engine)

    gen_config = GeneratorConfig(
        base_url=args.base_url,
        offered_rps=args.offered_rps,
        duration_s=args.duration_s,
        warmup_s=args.warmup_s,
        recovery_s=args.recovery_s,
        attempt_timeout_s=args.attempt_timeout_s,
        retry_policy=args.retry_policy,
        seed=args.seed,
        run_id=run_id,
        max_in_flight_logical=args.max_in_flight_logical,
        max_concurrent_attempts=args.max_concurrent_attempts,
        max_pending_scheduled=args.max_pending_scheduled,
        max_awaiting_retry=args.max_awaiting_retry,
        http_max_connections=args.http_max_connections,
        http_max_keepalive=args.http_max_keepalive,
    )

    async with build_http_client(gen_config) as client:
        for _ in range(60):
            try:
                health = await client.get("/health", timeout=2.0)
                if health.status_code == 200:
                    break
            except httpx.HTTPError:
                await asyncio.sleep(0.5)
        else:
            raise RuntimeError(f"API at {args.base_url} did not become ready")
        try:
            await client.post("/lab/experiment-004/reset-metrics", timeout=5.0)
        except httpx.HTTPError:
            pass

        ops_budget = args.offered_rps * (args.warmup_s + args.duration_s) + 10
        funding = args.amount_minor * max(1, int(ops_budget))
        if args.workload == "independent":
            plan = await setup_independent(
                client,
                pairs=args.pairs,
                amount_minor=args.amount_minor,
                funding_per_source=funding,
            )
        elif args.workload == "shared_source":
            plan = await setup_shared_source(
                client,
                destinations=args.pairs,
                amount_minor=args.amount_minor,
                funding=funding * args.pairs,
            )
        else:
            plan = await setup_mixed(
                client,
                independent_pairs=max(1, args.pairs // 2),
                hot_destinations=max(1, args.pairs // 2),
                amount_minor=args.amount_minor,
                independent_funding=funding,
                hot_funding=funding * args.pairs,
            )

        # Allow setup traffic to settle.
        await asyncio.sleep(getattr(args, "settle_s", 0.25))
        pre_pg = _pg_activity(engine)
        lab_before = await fetch_lab_metrics(client)
        started = datetime.now(UTC)
        measure_started = time.perf_counter()
        acc, gen_meta = await run_open_loop(client, plan, gen_config)
        measure_elapsed = time.perf_counter() - measure_started
        drain = await _drain(client, timeout_s=args.drain_timeout_s)
        lab_after = await fetch_lab_metrics(client)
        ended = datetime.now(UTC)

    cell = _cell_accounting(engine, run_id=run_id)
    with engine.connect() as conn:
        report = invariant_report(conn)
        viol = violations(conn)
        pg_version = conn.scalar(text("SHOW server_version"))
        global_transfers = int(conn.scalar(text("SELECT count(*) FROM transfers")) or 0)
        global_records = int(conn.scalar(text("SELECT count(*) FROM idempotency_records")) or 0)
    post_pg = _pg_activity(engine)

    rates = offered_vs_achieved(
        scheduled=acc.logical_scheduled,
        duration_s=max(args.duration_s, 1e-9),
        completed=acc.logical_completed,
        attempts=acc.attempts,
        dispatched=acc.logical_dispatched,
    )
    amplification = (
        round(acc.attempts / acc.logical_dispatched, 3) if acc.logical_dispatched else None
    )

    # Correlate client vs server for this run.
    server_commits = cell["distinct_committed_transfer_ids"]
    client_ok = acc.logical_completed
    client_unknown = acc.logical_unknown
    # Lower bound on server-committed-but-client-unknown cannot be exact without
    # per-key join of timeouts; report countable difference when server > client.
    server_minus_client = max(0, int(server_commits) - int(client_ok))

    payload: dict[str, Any] = {
        "experiment_id": "004",
        "evidence_generation": "corrected",
        "metric_semantics_version": 2,
        "scenario": args.scenario,
        "workload": plan.name,
        "retry_strategy": policy.name,
        "admission_strategy": args.admission_strategy,
        "run_id": run_id,
        "git_commit_sha": sha,
        "working_tree_dirty": dirty,
        "python_version": platform.python_version(),
        "postgresql_version": pg_version,
        "sqlalchemy_version": __import__("sqlalchemy").__version__,
        "fastapi_version": __import__("fastapi").__version__,
        "host": {
            "system": platform.system(),
            "processor": platform.processor(),
            "cpu_count": os.cpu_count(),
            "shared_resources_note": (
                "generator and API share this host unless orchestrated separately"
            ),
        },
        "base_url": args.base_url,
        "api_process": getattr(args, "api_process_meta", None),
        "uvicorn_workers": args.uvicorn_workers,
        "pool_config": {
            "pool_size": settings.db_pool_size,
            "max_overflow": settings.db_max_overflow,
            "pool_timeout": settings.db_pool_timeout,
        },
        "fault_injection": {
            "latency_mode": settings.experiment_004_latency_mode,
            "latency_ms": settings.experiment_004_latency_ms,
            "lab_enabled": settings.experiment_004_lab,
        },
        "offered_rps": args.offered_rps,
        "warmup_s": args.warmup_s,
        "duration_s": args.duration_s,
        "recovery_s": args.recovery_s,
        "seed": args.seed,
        "started_at": started.isoformat(),
        "ended_at": ended.isoformat(),
        "elapsed_wall_s": round(measure_elapsed, 3),
        "rates": rates,
        "retry_amplification_factor": amplification,
        "generator": {**acc.generator_summary(), **gen_meta},
        "attempts": acc.attempt_summary(),
        "logical_operations": acc.logical_summary(),
        "outcome_classification": {
            "client_confirmed_and_committed_lower_bound": min(client_ok, server_commits),
            "client_confirmed_completions": client_ok,
            "client_known_business_failures": acc.logical_failed,
            "client_unknown_outcomes": client_unknown,
            "server_commits_for_run": server_commits,
            "server_committed_minus_client_confirmed": server_minus_client,
            "note": (
                "Client timeout is not classified as a confirmed rollback. "
                "server_committed_minus_client_confirmed is a lower-bound gap indicator."
            ),
        },
        "database": {
            "global_transfers_total": global_transfers,
            "global_idempotency_records_total": global_records,
            "cell": cell,
            "duplicate_transfer_effects": cell["duplicate_key_transfer_id_groups"],
            "pre_activity": pre_pg,
            "post_activity": post_pg,
            "pool_metrics_before": None if lab_before is None else lab_before.get("pool"),
            "pool_metrics_after": None if lab_after is None else lab_after.get("pool"),
            "admission_before": None if lab_before is None else lab_before.get("admission"),
            "admission_after": None if lab_after is None else lab_after.get("admission"),
            "lock_wait_attribution": "partial_via_pg_stat_activity_only",
        },
        "recovery": drain,
        "financial_invariants": {
            "violations": viol,
            "report": report,
            "provisional": not bool(drain.get("quiescent")),
        },
        "known_missing_measurements": [
            "http_connection_acquire_wait_not_separately_instrumented_in_httpx",
            "host_cpu_percent_not_sampled",
            "docker_limits_not_auto_detected",
        ],
    }
    return payload


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--scenario", default="pilot")
    parser.add_argument(
        "--workload",
        choices=["independent", "shared_source", "mixed"],
        default="independent",
    )
    parser.add_argument("--pairs", type=int, default=8)
    parser.add_argument("--amount-minor", type=int, default=10)
    parser.add_argument("--offered-rps", type=float, required=True)
    parser.add_argument("--warmup-s", type=float, default=1.0)
    parser.add_argument("--duration-s", type=float, default=5.0)
    parser.add_argument("--recovery-s", type=float, default=1.0)
    parser.add_argument("--drain-timeout-s", type=float, default=5.0)
    parser.add_argument("--settle-s", type=float, default=0.25)
    parser.add_argument("--attempt-timeout-s", type=float, default=1.0)
    parser.add_argument("--retry-policy", choices=sorted(POLICIES), default="none")
    parser.add_argument(
        "--admission-strategy",
        default="off",
        help="Documented server setting; configure via API process env.",
    )
    parser.add_argument("--uvicorn-workers", type=int, default=1)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--repetition", type=int, default=1)
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--truncate-before", action="store_true")
    parser.add_argument("--max-in-flight-logical", type=int, default=2000)
    parser.add_argument("--max-concurrent-attempts", type=int, default=500)
    parser.add_argument("--max-pending-scheduled", type=int, default=2000)
    parser.add_argument("--max-awaiting-retry", type=int, default=2000)
    parser.add_argument("--http-max-connections", type=int, default=100)
    parser.add_argument("--http-max-keepalive", type=int, default=50)
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    payload = asyncio.run(run_cell(args))
    payload["repetition"] = args.repetition
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    print(
        json.dumps(
            {
                "run_id": payload["run_id"],
                "completed": payload["logical_operations"]["completed"],
                "attempts": payload["attempts"]["total_attempts"],
                "server_commits": payload["database"]["cell"]["distinct_committed_transfer_ids"],
                "violations": payload["financial_invariants"]["violations"],
                "duplicate_transfer_effects": payload["database"]["duplicate_transfer_effects"],
                "quiescent": payload["recovery"]["quiescent"],
                "p99_http_wall_ms": payload["attempts"]["http_wall_latency_ms"]["p99"],
                "timeout_overshoot_p99_ms": payload["attempts"]["timeout_overshoot_ms"]["p99"],
            },
            indent=2,
        )
    )
    if payload["financial_invariants"]["violations"]:
        return 2
    if payload["database"]["duplicate_transfer_effects"]:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
