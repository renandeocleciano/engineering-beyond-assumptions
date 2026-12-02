"""Corrected Experiment 005 evidence cells (schema v2 metrics).

Preserves original `results/matrix/` untouched. Writes under `results/corrected/`.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.laboratory import require_laboratory_database_url, reset_experiment_005_state
from app.payments.metrics import ProviderCallMetrics
from app.payments.provider_client import ProviderClient
from app.payments.reconciliation import audit_external_charges, reconcile_payment
from app.payments.service import execute_payment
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
)
from provider.settings import ProviderSettings

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_SCHEMA_VERSION = 2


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


def _bootstrap_provider(provider_database_url: str) -> None:
    env = os.environ.copy()
    env["PROVIDER_DATABASE_URL"] = provider_database_url
    subprocess.check_call(
        [sys.executable, "-m", "provider.bootstrap"], cwd=str(ROOT), env=env
    )


def run_provider_idempotent_repeated(
    *,
    output: Path,
    repetition: int,
    preferred_api_port: int,
    preferred_provider_port: int,
    log_dir: Path,
) -> dict[str, Any]:
    """At least two real HTTP charge submissions with the same provider key."""
    database_url = require_laboratory_database_url()
    provider_url = ProviderSettings().provider_database_url
    require_laboratory_database_url(provider_url)
    _bootstrap_provider(provider_url)
    engine = create_engine(database_url)
    reset_experiment_005_state(engine)

    run_id = f"provider_idempotent_repeated-r{repetition}-{uuid.uuid4().hex[:8]}"
    provider_port = choose_available_port(preferred_provider_port)
    api_port = choose_available_port(preferred_api_port)
    provider = start_provider(
        port=provider_port,
        env={
            "PROVIDER_DATABASE_URL": provider_url,
            "PROVIDER_LAB": "true",
            "PROVIDER_ENFORCE_IDEMPOTENCY": "true",
            "PROVIDER_CLIENT_TIMEOUT_S": "0.15",
        },
        log_dir=log_dir,
        run_id=run_id,
    )
    api = start_api(
        port=api_port,
        env={
            "DATABASE_URL": database_url,
            "EXPERIMENT_005_LAB": "true",
            "PROVIDER_BASE_URL": f"http://127.0.0.1:{provider_port}",
            "PROVIDER_HTTP_TIMEOUT_S": "0.15",
        },
        log_dir=log_dir,
        run_id=run_id,
    )
    metrics = ProviderCallMetrics()
    evidence: dict[str, Any] = {
        "evidence_schema_version": EVIDENCE_SCHEMA_VERSION,
        "experiment": "005",
        "scenario": "provider_idempotent_repeated_submission",
        "strategy": "provider_idempotent",
        "repetition": repetition,
        "run_id": run_id,
    }
    try:
        wait_healthy(provider.base_url, path="/provider/health")
        wait_healthy(api.base_url, path="/health")
        with httpx.Client(base_url=provider.base_url, timeout=2.0) as http:
            http.post("/lab/provider/configure", json={"enforce_idempotency": True})

        client = ProviderClient(base_url=provider.base_url, metrics=metrics)
        key = f"e5-corr-idem-{run_id}"
        first = execute_payment(
            idempotency_key=key,
            amount_minor=1000,
            currency="USD",
            recovery_strategy="provider_idempotent",
            fault_mode="lose_response",
            provider=client,
            metrics=metrics,
        )
        assert first.payment.status == "UNKNOWN"
        second = client.create_charge(
            merchant_reference=first.payment.merchant_reference,
            amount_minor=1000,
            currency="USD",
            request_fingerprint=first.payment.request_fingerprint,
            idempotency_key=key,
            purpose="normal_submission",
        )
        recon = reconcile_payment(first.payment.id, client=client, metrics=metrics)
        SessionLocal = sessionmaker(engine)
        with SessionLocal() as session:
            local = local_payment_snapshot(session)
        provider_snap = provider_charge_snapshot(
            merchant_references=[first.payment.merchant_reference]
        )
        sha, dirty = _git_meta()
        snap = metrics.snapshot()
        evidence.update(
            {
                "git_sha": sha,
                "working_tree_dirty": dirty,
                "logical_payment_intentions": 1,
                "http_submission_count": snap["provider_charge_submissions"],
                "provider_charge_count": provider_snap["provider_committed_charges"],
                "idempotency_replay_count": 1 if second.idempotent_replay else 0,
                "duplicate_external_charges": duplicate_external_charges(provider_snap),
                "status_lookup_count": snap["provider_status_lookups"],
                "timeout_count": snap["provider_timeouts"],
                "metrics_v2": snap,
                "second_submission_same_charge_id": (
                    second.ok
                    and second.charge_id is not None
                    and second.idempotent_replay
                ),
                "final_local_payment_status": recon.status,
                "external_discrepancy_status": recon.external_discrepancy_status,
                "reconciliation_outcome": recon.action,
                "recovery_actions": ["lose_response", "second_http_submission", "reconcile"],
                "provider_pid": provider.pid,
                "api_pid": api.pid,
                "local_snapshot": local,
                "provider_snapshot": provider_snap,
                "financial_invariant_violations": financial_invariant_violations(
                    local, provider_snap
                ),
                "postgres_version": postgres_version(database_url),
                "database_isolation": {
                    "api_db": "experiments",
                    "provider_db": "experiments_provider",
                },
                "known_limitations": [
                    "Application-level lose_response stall, not kernel partition.",
                    "Simulator idempotency, not a commercial gateway contract.",
                ],
                "recorded_at": datetime.now(UTC).isoformat(),
            }
        )
    finally:
        stop_process(api)
        stop_process(provider)
        engine.dispose()

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return evidence


def run_post_success_discrepancy_cell(
    *,
    output: Path,
    repetition: int,
    preferred_api_port: int,
    preferred_provider_port: int,
    log_dir: Path,
) -> dict[str, Any]:
    database_url = require_laboratory_database_url()
    provider_url = ProviderSettings().provider_database_url
    require_laboratory_database_url(provider_url)
    _bootstrap_provider(provider_url)
    engine = create_engine(database_url)
    reset_experiment_005_state(engine)
    run_id = f"post_success_discrepancy-r{repetition}-{uuid.uuid4().hex[:8]}"
    provider_port = choose_available_port(preferred_provider_port)
    api_port = choose_available_port(preferred_api_port)
    provider = start_provider(
        port=provider_port,
        env={
            "PROVIDER_DATABASE_URL": provider_url,
            "PROVIDER_LAB": "true",
            "PROVIDER_ENFORCE_IDEMPOTENCY": "false",
            "PROVIDER_CLIENT_TIMEOUT_S": "0.15",
        },
        log_dir=log_dir,
        run_id=run_id,
    )
    api = start_api(
        port=api_port,
        env={
            "DATABASE_URL": database_url,
            "EXPERIMENT_005_LAB": "true",
            "PROVIDER_BASE_URL": f"http://127.0.0.1:{provider_port}",
            "PROVIDER_HTTP_TIMEOUT_S": "0.15",
        },
        log_dir=log_dir,
        run_id=run_id,
    )
    metrics = ProviderCallMetrics()
    evidence: dict[str, Any] = {
        "evidence_schema_version": EVIDENCE_SCHEMA_VERSION,
        "experiment": "005",
        "scenario": "post_success_late_external_duplicate",
        "strategy": "conservative",
        "repetition": repetition,
        "run_id": run_id,
    }
    try:
        wait_healthy(provider.base_url, path="/provider/health")
        wait_healthy(api.base_url, path="/health")
        client = ProviderClient(base_url=provider.base_url, metrics=metrics)
        key = f"e5-corr-disc-{run_id}"
        first = execute_payment(
            idempotency_key=key,
            amount_minor=1000,
            currency="USD",
            recovery_strategy="conservative",
            provider=client,
            metrics=metrics,
        )
        assert first.payment.status == "SUCCEEDED"
        late = client.create_charge(
            merchant_reference=first.payment.merchant_reference,
            amount_minor=1000,
            currency="USD",
            request_fingerprint=first.payment.request_fingerprint,
            purpose="normal_submission",
        )
        assert late.ok
        audit = audit_external_charges(first.payment.id, client=client, metrics=metrics)
        SessionLocal = sessionmaker(engine)
        with SessionLocal() as session:
            local = local_payment_snapshot(session)
        provider_snap = provider_charge_snapshot(
            merchant_references=[first.payment.merchant_reference]
        )
        sha, dirty = _git_meta()
        snap = metrics.snapshot()
        evidence.update(
            {
                "git_sha": sha,
                "working_tree_dirty": dirty,
                "logical_payment_intentions": 1,
                "http_submission_count": snap["provider_charge_submissions"],
                "provider_charge_count": provider_snap["provider_committed_charges"],
                "idempotency_replay_count": 0,
                "duplicate_external_charges": duplicate_external_charges(provider_snap),
                "status_lookup_count": snap["provider_status_lookups"],
                "timeout_count": snap["provider_timeouts"],
                "metrics_v2": snap,
                "final_local_payment_status": audit.status,
                "external_discrepancy_status": audit.external_discrepancy_status,
                "reconciliation_outcome": audit.action,
                "recovery_actions": ["success", "late_external_charge", "post_success_audit"],
                "provider_pid": provider.pid,
                "api_pid": api.pid,
                "local_snapshot": local,
                "provider_snapshot": provider_snap,
                "financial_invariant_violations": financial_invariant_violations(
                    local, provider_snap
                ),
                "postgres_version": postgres_version(database_url),
                "database_isolation": {
                    "api_db": "experiments",
                    "provider_db": "experiments_provider",
                },
                "known_limitations": [
                    "Ordinary lookup only; delayed visibility can postpone detection.",
                    "No automatic refund/reversal.",
                    "PaymentOperation is not Exp002 ledger settlement.",
                ],
                "recorded_at": datetime.now(UTC).isoformat(),
            }
        )
    finally:
        stop_process(api)
        stop_process(provider)
        engine.dispose()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experiment 005 corrected evidence runner")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "experiments/experiment_005/results/corrected",
    )
    parser.add_argument("--api-port", type=int, default=8050)
    parser.add_argument("--provider-port", type=int, default=8051)
    args = parser.parse_args(argv)
    log_dir = args.output_dir / "logs"
    results: list[dict[str, Any]] = []
    for rep in range(1, args.repetitions + 1):
        results.append(
            run_provider_idempotent_repeated(
                output=args.output_dir / f"provider_idempotent_repeated-r{rep}.json",
                repetition=rep,
                preferred_api_port=args.api_port,
                preferred_provider_port=args.provider_port,
                log_dir=log_dir,
            )
        )
        results.append(
            run_post_success_discrepancy_cell(
                output=args.output_dir / f"post_success_discrepancy-r{rep}.json",
                repetition=rep,
                preferred_api_port=args.api_port,
                preferred_provider_port=args.provider_port,
                log_dir=log_dir,
            )
        )
        time.sleep(0.05)
    summary = args.output_dir / "corrected-summary.json"
    summary.write_text(
        json.dumps({"count": len(results), "cells": results}, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
