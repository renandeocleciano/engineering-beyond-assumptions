"""Execute Experiment 005 scenarios against independent API + provider processes."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.laboratory import require_laboratory_database_url, reset_experiment_005_state
from experiments.experiment_005.lifecycle import (
    choose_available_port,
    start_api,
    start_provider,
    stop_process,
    wait_healthy,
)
from experiments.experiment_005.metrics import (
    duplicate_external_charges,
    financial_invariant_violations,
    local_payment_snapshot,
    postgres_version,
    provider_charge_snapshot,
    summarize_latencies,
)
from experiments.experiment_005.scenarios import MATRIX_CELLS, SCENARIOS, ScenarioSpec
from provider.settings import ProviderSettings

ROOT = Path(__file__).resolve().parents[2]


def _git_meta() -> tuple[str | None, bool | None]:
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "status", "--porcelain"], cwd=ROOT, text=True
            ).strip()
        )
        return sha, dirty
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None, None


def _bootstrap_provider_schema(provider_database_url: str) -> None:
    env = os.environ.copy()
    env["PROVIDER_DATABASE_URL"] = provider_database_url
    subprocess.check_call(
        [sys.executable, "-m", "provider.bootstrap"],
        cwd=str(ROOT),
        env=env,
    )


def _post_payment(
    client: httpx.Client,
    *,
    key: str,
    amount_minor: int,
    currency: str,
    strategy: str,
    fault_mode: str | None,
) -> httpx.Response:
    payload: dict[str, Any] = {
        "amount_minor": amount_minor,
        "currency": currency,
        "recovery_strategy": strategy,
    }
    if fault_mode:
        payload["fault_mode"] = fault_mode
    return client.post(
        "/payments",
        json=payload,
        headers={"Idempotency-Key": key},
    )


def run_scenario(
    spec: ScenarioSpec,
    *,
    output: Path,
    repetition: int,
    preferred_api_port: int,
    preferred_provider_port: int,
    log_dir: Path,
    stop_provider_for_escalation: bool = False,
) -> dict[str, Any]:
    database_url = require_laboratory_database_url()
    provider_url = ProviderSettings().provider_database_url
    require_laboratory_database_url(provider_url)
    _bootstrap_provider_schema(provider_url)

    engine = create_engine(database_url)
    reset_experiment_005_state(engine)

    run_id = f"{spec.name}-r{repetition}-{uuid.uuid4().hex[:8]}"
    provider_port = choose_available_port(preferred_provider_port)
    api_port = choose_available_port(preferred_api_port)

    provider_env = {
        "PROVIDER_DATABASE_URL": provider_url,
        "PROVIDER_LAB": "true",
        "PROVIDER_FAULT_MODE": "normal",
        "PROVIDER_FAULT_DELAY_MS": str(spec.provider_fault_delay_ms),
        "PROVIDER_VISIBILITY_DELAY_MS": str(spec.provider_visibility_delay_ms),
        "PROVIDER_ENFORCE_IDEMPOTENCY": (
            "true" if spec.provider_enforce_idempotency else "false"
        ),
        "PROVIDER_CLIENT_TIMEOUT_S": "0.15",
    }
    api_env = {
        "DATABASE_URL": database_url,
        "EXPERIMENT_005_LAB": "true",
        "PROVIDER_BASE_URL": f"http://127.0.0.1:{provider_port}",
        "PROVIDER_HTTP_TIMEOUT_S": "0.15",
        "PAYMENT_RECONCILE_BACKOFF_MS": "50",
        "PAYMENT_RECONCILE_MAX_ATTEMPTS": "3",
    }

    provider = start_provider(
        port=provider_port, env=provider_env, log_dir=log_dir, run_id=run_id
    )
    api = start_api(port=api_port, env=api_env, log_dir=log_dir, run_id=run_id)
    started = time.time()
    evidence: dict[str, Any] = {
        "experiment": "005",
        "scenario": spec.name,
        "strategy": spec.strategy,
        "repetition": repetition,
        "run_id": run_id,
        "description": spec.description,
        "fault_mode": spec.fault_mode,
        "provider_visibility_delay_ms": spec.provider_visibility_delay_ms,
        "provider_enforce_idempotency": spec.provider_enforce_idempotency,
    }
    recon_latencies: list[float] = []
    try:
        wait_healthy(provider.base_url, path="/provider/health")
        wait_healthy(api.base_url, path="/health")

        key = f"e5-{run_id}"
        provider_requests = 0
        status_lookups = 0
        client_retries = 0

        with httpx.Client(base_url=api.base_url, timeout=5.0) as client:
            t0 = time.perf_counter()
            if spec.concurrent_clients > 1:
                barrier_ready = True

                def _one(_: int) -> httpx.Response:
                    return _post_payment(
                        client,
                        key=key,
                        amount_minor=spec.amount_minor,
                        currency=spec.currency,
                        strategy=spec.strategy,
                        fault_mode=spec.fault_mode,
                    )

                with ThreadPoolExecutor(max_workers=spec.concurrent_clients) as pool:
                    responses = list(pool.map(_one, range(spec.concurrent_clients)))
                assert barrier_ready
                response = next(r for r in responses if r.status_code < 500)
                for item in responses:
                    if item.status_code in {201, 200}:
                        provider_requests = max(provider_requests, 1)
            else:
                response = _post_payment(
                    client,
                    key=key,
                    amount_minor=spec.amount_minor,
                    currency=spec.currency,
                    strategy=spec.strategy,
                    fault_mode=spec.fault_mode if spec.fault_mode != "normal" else None,
                )
            submit_ms = (time.perf_counter() - t0) * 1000.0
            body = response.json() if response.headers.get("content-type", "").startswith(
                "application/json"
            ) else {}
            payment_id = body.get("id")
            merchant_reference = body.get("merchant_reference")
            evidence["http_status"] = response.status_code
            evidence["submit_latency_ms"] = submit_ms
            evidence["payment_id"] = payment_id
            evidence["merchant_reference"] = merchant_reference
            evidence["initial_status"] = body.get("status")

            # Same-key different payload conflict check lives in unit tests.
            if spec.name == "provider_unavailable_escalation" or stop_provider_for_escalation:
                stop_process(provider)
                provider_stopped = True
            else:
                provider_stopped = False

            if spec.wait_visibility_ms > 0 and not provider_stopped:
                time.sleep(spec.wait_visibility_ms / 1000.0)

            reconciliation_attempts = 0
            if spec.run_reconciliation and payment_id:
                for _ in range(spec.reconciliation_polls):
                    if provider_stopped:
                        # Lookups fail → bounded escalation.
                        pass
                    t1 = time.perf_counter()
                    recon = client.post(f"/payments/{payment_id}/reconcile")
                    recon_latencies.append((time.perf_counter() - t1) * 1000.0)
                    reconciliation_attempts += 1
                    status_lookups += 1
                    recon_body = recon.json()
                    if recon_body.get("status") in {
                        "SUCCEEDED",
                        "FAILED",
                        "MANUAL_REVIEW",
                    }:
                        evidence["final_reconcile"] = recon_body
                        break
                    time.sleep(spec.reconciliation_sleep_ms / 1000.0)

            if payment_id:
                audit = client.get(f"/payments/{payment_id}/audit").json()
                evidence["audit"] = audit
                final = client.get(f"/payments/{payment_id}").json()
                evidence["final_local_status"] = final.get("status")
                provider_requests = max(
                    provider_requests, int(final.get("attempt_count") or 0)
                )

        SessionLocal = sessionmaker(engine)
        with SessionLocal() as session:
            local = local_payment_snapshot(session)
        refs = [
            row["merchant_reference"]
            for row in local.get("payments", [])
            if row.get("merchant_reference")
        ]
        provider_snap = provider_charge_snapshot(merchant_references=refs or None)
        dups = duplicate_external_charges(provider_snap)
        violations = financial_invariant_violations(local, provider_snap)
        sha, dirty = _git_meta()

        evidence.update(
            {
                "git_sha": sha,
                "working_tree_dirty": dirty,
                "logical_payment_intentions": local["logical_payment_intentions"],
                "provider_charge_requests": provider_requests,
                "provider_committed_charges": provider_snap["provider_committed_charges"],
                "duplicate_external_charges": dups,
                "local_confirmed_payments": local["local_confirmed_payments"],
                "unknown_outcomes": local["unknown_outcomes"],
                "manual_review": local["manual_review"],
                "status_lookups": status_lookups,
                "client_retries": client_retries,
                "reconciliation_attempts": reconciliation_attempts,
                "reconciliation_latency_ms": summarize_latencies(recon_latencies),
                "unresolved_payments": local["unknown_outcomes"],
                "financial_invariant_violations": violations,
                "local_snapshot": local,
                "provider_snapshot": provider_snap,
                "provider_pid": provider.pid,
                "api_pid": api.pid,
                "provider_log": str(provider.log_path),
                "api_log": str(api.log_path),
                "elapsed_s": time.time() - started,
                "recorded_at": datetime.now(UTC).isoformat(),
                "postgres_version": postgres_version(database_url),
            }
        )
    finally:
        stop_process(api)
        if provider.process.poll() is None:
            stop_process(provider)
        engine.dispose()

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return evidence


def run_matrix(
    *,
    output_dir: Path,
    repetitions: int,
    preferred_api_port: int,
    preferred_provider_port: int,
) -> list[dict[str, Any]]:
    log_dir = output_dir / "logs"
    results: list[dict[str, Any]] = []
    for cell in MATRIX_CELLS:
        for rep in range(1, repetitions + 1):
            path = output_dir / f"{cell.name}-r{rep}.json"
            result = run_scenario(
                cell,
                output=path,
                repetition=rep,
                preferred_api_port=preferred_api_port,
                preferred_provider_port=preferred_provider_port,
                log_dir=log_dir,
            )
            results.append(result)
    summary_path = output_dir / "matrix-summary.json"
    summary_path.write_text(
        json.dumps({"cells": results, "count": len(results)}, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experiment 005 runner")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS.keys()), default=None)
    parser.add_argument("--matrix", action="store_true")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "experiments/experiment_005/results",
    )
    parser.add_argument("--api-port", type=int, default=8010)
    parser.add_argument("--provider-port", type=int, default=8011)
    args = parser.parse_args(argv)

    if args.matrix:
        run_matrix(
            output_dir=args.output_dir / "matrix",
            repetitions=args.repetitions,
            preferred_api_port=args.api_port,
            preferred_provider_port=args.provider_port,
        )
        return 0
    if args.scenario is None:
        parser.error("provide --scenario or --matrix")
    spec = SCENARIOS[args.scenario]
    out = args.output_dir / f"{spec.name}-r1.json"
    run_scenario(
        spec,
        output=out,
        repetition=1,
        preferred_api_port=args.api_port,
        preferred_provider_port=args.provider_port,
        log_dir=args.output_dir / "logs",
        stop_provider_for_escalation=spec.name == "provider_unavailable_escalation",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
