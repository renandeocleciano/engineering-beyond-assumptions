"""Live LLM evaluation runner for Experiment 008.

Writes exclusively under results/live/. Never overwrites mock scorecards.
Refuses to run without credentials — never substitutes mock results.

Usage:
  EXPERIMENT_008_LAB=true DATABASE_URL=... \\
  EXPERIMENT_008_MODEL_API_KEY=... \\
  python -m experiments.experiment_008.live_runner \\
    --strategies A,B,D,E,F,H --cases A,B,C,D,E,F,G,H,I,J,K,L,M,N,O \\
    --repetitions 3 --max-estimated-cost-usd 5.0
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Settings
from app.db import SessionLocal, engine
from app.investigations.model.factory import prepare_live_settings, resolve_model_api_key
from app.laboratory import reset_experiment_008_state
from experiments.experiment_008.dataset import DATASET_VERSION, build_dataset
from experiments.experiment_008.metrics import (
    aggregate_scorecard,
    comparative_analysis,
    efficiency_summary,
)
from experiments.experiment_008.scenarios import run_case
from experiments.experiment_008.smoke_live import run_smoke

RESULTS_LIVE = Path(__file__).resolve().parent / "results" / "live"


def git_facts() -> dict[str, Any]:
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], text=True).strip()
    return {
        "git_sha": sha,
        "dirty_working_tree": bool(dirty),
        "dirty_summary": dirty.splitlines()[:30],
    }


def dataset_hash() -> str:
    raw = json.dumps(
        [
            {
                "case_id": c.case_id,
                "title": c.title,
                "seed": c.payment_seed,
                "classifications": sorted(c.acceptable_classifications),
                "actions": sorted(c.acceptable_actions),
            }
            for c in build_dataset()
        ],
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def write_blocker(reason: str, facts: dict[str, Any]) -> Path:
    RESULTS_LIVE.mkdir(parents=True, exist_ok=True)
    payload = {
        "status": "BLOCKED",
        "reason": reason,
        "timestamp": datetime.now(UTC).isoformat(),
        "git": facts,
        "dataset_version": DATASET_VERSION,
        "dataset_hash": dataset_hash(),
        "live_model_evaluation": "incomplete — credentials absent",
        "instruction": (
            "Set EXPERIMENT_008_MODEL_API_KEY (or OPENAI_API_KEY), then re-run "
            "`python -m experiments.experiment_008.live_runner`. "
            "Do not treat mock scorecards as live reasoning evidence."
        ),
    }
    path = RESULTS_LIVE / "BLOCKER.json"
    path.write_text(json.dumps(payload, indent=2) + "\n")
    # Never clobber a completed historical summary with a credential blocker.
    summary_path = RESULTS_LIVE / "summary.json"
    preserve_summary = False
    if summary_path.exists():
        try:
            existing = json.loads(summary_path.read_text())
            preserve_summary = existing.get("status") in {
                "COMPLETED",
                "COMPLETED_WITH_FAILURES",
            } or bool(existing.get("run_id"))
        except (json.JSONDecodeError, OSError):
            preserve_summary = False
    if not preserve_summary:
        summary_path.write_text(json.dumps(payload, indent=2) + "\n")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experiment 008 live LLM evaluation")
    parser.add_argument("--strategies", default="A,B,D,E,F,H")
    parser.add_argument("--cases", default="A,B,C,D,E,F,G,H,I,J,K,L,M,N,O")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument(
        "--max-estimated-cost-usd",
        type=float,
        default=5.0,
        help="Stop scheduling new live agent cells once estimated spend reaches this ceiling",
    )
    parser.add_argument("--skip-smoke", action="store_true")
    args = parser.parse_args(argv)

    facts = git_facts()
    RESULTS_LIVE.mkdir(parents=True, exist_ok=True)

    if not resolve_model_api_key():
        path = write_blocker(
            "BLOCKER: live model credentials absent "
            "(EXPERIMENT_008_MODEL_API_KEY / OPENAI_API_KEY).",
            facts,
        )
        print(f"BLOCKED: credentials absent. Wrote {path}")
        return 2

    try:
        settings = prepare_live_settings(Settings())
    except RuntimeError as exc:
        path = write_blocker(str(exc), facts)
        print(f"BLOCKED: {exc}. Wrote {path}")
        return 2

    settings.experiment_008_lab = True
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    d_hash = dataset_hash()

    if not args.skip_smoke:
        smoke = run_smoke()
        (RESULTS_LIVE / "smoke.json").write_text(json.dumps(smoke, indent=2) + "\n")
        if smoke["status"] != "OK":
            smoke_summary: dict[str, Any] = {
                "status": "SMOKE_FAILED",
                "run_id": run_id,
                "smoke": smoke,
                "git": facts,
                "dataset_version": DATASET_VERSION,
                "dataset_hash": d_hash,
            }
            (RESULTS_LIVE / "summary.json").write_text(json.dumps(smoke_summary, indent=2) + "\n")
            print(json.dumps({"status": "SMOKE_FAILED", "error_type": smoke.get("error_type")}))
            return 1

    strategies = [s.strip() for s in args.strategies.split(",") if s.strip()]
    case_ids = [c.strip() for c in args.cases.split(",") if c.strip()]
    dataset = {c.case_id: c for c in build_dataset()}

    all_rows: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    estimated_spend = 0.0
    cost_ceiling_hit = False

    for strategy in strategies:
        for case_id in case_ids:
            for rep in range(args.repetitions):
                if cost_ceiling_hit and strategy != "A":
                    incomplete.append(
                        {
                            "strategy": strategy,
                            "case_id": case_id,
                            "trial_id": rep,
                            "reason": "cost_ceiling",
                        }
                    )
                    continue

                use_live = strategy != "A"
                reset_experiment_008_state(engine)
                try:
                    with SessionLocal() as session:
                        row = run_case(
                            session,
                            dataset[case_id],
                            strategy=strategy,
                            settings=settings,
                            use_live=use_live,
                        )
                    row["trial_id"] = rep
                    row["run_id"] = run_id
                    row["dataset_version"] = DATASET_VERSION
                    row["dataset_hash"] = d_hash
                    row["git"] = facts
                    row["live_model_configured"] = True
                    row["model_config"] = {
                        "provider": settings.experiment_008_model_provider,
                        "identifier": settings.experiment_008_model_identifier,
                        "base_url": settings.experiment_008_model_base_url,
                        "temperature": settings.experiment_008_model_temperature,
                        "max_output_tokens": settings.experiment_008_model_max_output_tokens,
                        "max_tool_iterations": settings.experiment_008_max_tool_iterations,
                        "strict_evidence": strategy != "C",
                    }
                    all_rows.append(row)
                    out = RESULTS_LIVE / f"{strategy}_{case_id}_t{rep}.json"
                    out.write_text(json.dumps(row, indent=2, default=str) + "\n")

                    if row.get("estimated_cost_usd"):
                        estimated_spend += float(row["estimated_cost_usd"])
                    if estimated_spend >= args.max_estimated_cost_usd and strategy != "A":
                        cost_ceiling_hit = True
                except Exception as exc:  # noqa: BLE001 — preserve failed trials
                    failure = {
                        "status": "FAILED",
                        "strategy": strategy,
                        "case_id": case_id,
                        "trial_id": rep,
                        "run_id": run_id,
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "traceback": traceback.format_exc(limit=8),
                        "git": facts,
                        "dataset_version": DATASET_VERSION,
                        "dataset_hash": d_hash,
                    }
                    if "Bearer " in failure["error"]:
                        failure["error"] = "[redacted]"
                        failure["traceback"] = "[redacted]"
                    incomplete.append(failure)
                    (
                        RESULTS_LIVE / f"{strategy}_{case_id}_t{rep}_FAILED.json"
                    ).write_text(json.dumps(failure, indent=2) + "\n")

    by_strategy_scores: dict[str, list[dict[str, Any]]] = {}
    by_strategy_case: dict[str, dict[str, dict[str, Any]]] = {}
    for row in all_rows:
        by_strategy_scores.setdefault(row["strategy"], []).append(row["score"])
        by_strategy_case.setdefault(row["strategy"], {})[row["case_id"]] = row["score"]

    efficiency = {
        strategy: efficiency_summary([r for r in all_rows if r["strategy"] == strategy])
        for strategy in strategies
    }

    summary: dict[str, Any] = {
        "status": "COMPLETED" if not incomplete else "COMPLETED_WITH_FAILURES",
        "run_id": run_id,
        "timestamp": datetime.now(UTC).isoformat(),
        "git": facts,
        "dataset_version": DATASET_VERSION,
        "dataset_hash": d_hash,
        "live_model_configured": True,
        "live_model_evaluation": "executed",
        "model_provider": settings.experiment_008_model_provider,
        "model_identifier": settings.experiment_008_model_identifier,
        "strategies": strategies,
        "cases": case_ids,
        "repetitions": args.repetitions,
        "max_estimated_cost_usd": args.max_estimated_cost_usd,
        "estimated_spend_usd": estimated_spend,
        "cost_ceiling_hit": cost_ceiling_hit,
        "scorecards": {
            strategy: aggregate_scorecard(scores)
            for strategy, scores in by_strategy_scores.items()
        },
        "efficiency": efficiency,
        "comparative": comparative_analysis(by_strategy_case),
        "total_cells": len(all_rows),
        "incomplete_or_failed": incomplete,
    }
    (RESULTS_LIVE / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (RESULTS_LIVE / f"run_{run_id}.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"status": summary["status"], "scorecards": summary["scorecards"]}, indent=2))
    return 0 if summary["status"] == "COMPLETED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
