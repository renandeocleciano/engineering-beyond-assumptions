"""Remediation evaluation runner for Experiment 008.

Writes exclusively under results/remediation_v1/<run_id>/.
Never overwrites or rewrites historical live run 20261210T150042Z.
Refuses live cells without credentials — never substitutes mock as live.

Usage:
  EXPERIMENT_008_LAB=true DATABASE_URL=... \\
  EXPERIMENT_008_MODEL_API_KEY=... \\
  python -m experiments.experiment_008.remediation_runner \\
    --strategies A,D,I --cases A,B,C,D,E,F,G,H,I,J,K,L,M,N,O \\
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
    hybrid_routing_summary,
)
from experiments.experiment_008.scenarios import run_case
from experiments.experiment_008.smoke_live import run_smoke

RESULTS_ROOT = Path(__file__).resolve().parent / "results" / "remediation_v1"
HISTORICAL_LIVE_RUN = "20261210T150042Z"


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


def write_incomplete(run_dir: Path, reason: str, facts: dict[str, Any]) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "status": "INCOMPLETE",
        "reason": reason,
        "timestamp": datetime.now(UTC).isoformat(),
        "git": facts,
        "dataset_version": DATASET_VERSION,
        "dataset_hash": dataset_hash(),
        "historical_live_run_preserved": HISTORICAL_LIVE_RUN,
        "live_model_evaluation": "incomplete — credentials absent",
        "instruction": (
            "Set EXPERIMENT_008_MODEL_API_KEY (or OPENAI_API_KEY) with a rotated key, "
            "then re-run `python -m experiments.experiment_008.remediation_runner`. "
            "Do not substitute mock results for remediation live evaluation."
        ),
    }
    path = run_dir / "INCOMPLETE.json"
    path.write_text(json.dumps(payload, indent=2) + "\n")
    (run_dir / "summary.json").write_text(json.dumps(payload, indent=2) + "\n")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experiment 008 remediation evaluation")
    parser.add_argument("--strategies", default="A,D,I")
    parser.add_argument("--cases", default="A,B,C,D,E,F,G,H,I,J,K,L,M,N,O")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--max-estimated-cost-usd", type=float, default=5.0)
    parser.add_argument("--skip-smoke", action="store_true")
    parser.add_argument(
        "--run-id",
        default="",
        help="Optional fixed run id; default is UTC timestamp",
    )
    args = parser.parse_args(argv)

    facts = git_facts()
    run_id = args.run_id or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    if run_id == HISTORICAL_LIVE_RUN:
        raise SystemExit(
            f"Refusing to write remediation results into historical live run id "
            f"{HISTORICAL_LIVE_RUN}"
        )
    run_dir = RESULTS_ROOT / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    if not resolve_model_api_key():
        path = write_incomplete(
            run_dir,
            "INCOMPLETE: live model credentials absent "
            "(EXPERIMENT_008_MODEL_API_KEY / OPENAI_API_KEY).",
            facts,
        )
        print(f"INCOMPLETE: credentials absent. Wrote {path}")
        return 2

    try:
        settings = prepare_live_settings(Settings())
    except RuntimeError as exc:
        path = write_incomplete(run_dir, str(exc), facts)
        print(f"INCOMPLETE: {exc}. Wrote {path}")
        return 2

    settings.experiment_008_lab = True
    settings.experiment_008_structured_final = True
    settings.experiment_008_final_output_regeneration = True
    settings.experiment_008_max_final_regenerations = 1
    d_hash = dataset_hash()

    if not args.skip_smoke:
        smoke = run_smoke()
        (run_dir / "smoke.json").write_text(json.dumps(smoke, indent=2) + "\n")
        if smoke["status"] != "OK":
            smoke_summary: dict[str, Any] = {
                "status": "SMOKE_FAILED",
                "run_id": run_id,
                "smoke": smoke,
                "git": facts,
                "dataset_version": DATASET_VERSION,
                "dataset_hash": d_hash,
                "historical_live_run_preserved": HISTORICAL_LIVE_RUN,
            }
            (run_dir / "summary.json").write_text(json.dumps(smoke_summary, indent=2) + "\n")
            print(json.dumps({"status": "SMOKE_FAILED", "error_type": smoke.get("error_type")}))
            return 1

    strategies = [s.strip() for s in args.strategies.split(",") if s.strip()]
    case_ids = [c.strip() for c in args.cases.split(",") if c.strip()]
    dataset = {c.case_id: c for c in build_dataset()}

    all_rows: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    estimated_spend = 0.0
    cost_ceiling_hit = False
    failure_class_counts: dict[str, int] = {}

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
                    row["remediation"] = {
                        "structured_final": True,
                        "final_output_regeneration": True,
                        "max_final_regenerations": 1,
                        "evidence_contract": "gateway_tool_call_id",
                        "historical_baseline_run": HISTORICAL_LIVE_RUN,
                    }
                    row["model_config"] = {
                        "provider": settings.experiment_008_model_provider,
                        "identifier": settings.experiment_008_model_identifier,
                        "base_url": settings.experiment_008_model_base_url,
                        "temperature": settings.experiment_008_model_temperature,
                        "max_output_tokens": settings.experiment_008_model_max_output_tokens,
                        "max_tool_iterations": settings.experiment_008_max_tool_iterations,
                        "strict_evidence": strategy != "C",
                        "structured_final": True,
                    }
                    all_rows.append(row)
                    out = run_dir / f"{strategy}_{case_id}_t{rep}.json"
                    out.write_text(json.dumps(row, indent=2, default=str) + "\n")

                    fc = (row.get("result") or {}).get("failure_class")
                    if fc:
                        failure_class_counts[str(fc)] = failure_class_counts.get(str(fc), 0) + 1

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
                    if "Bearer " in failure["error"] or "sk-" in failure["error"]:
                        failure["error"] = "[redacted]"
                        failure["traceback"] = "[redacted]"
                    incomplete.append(failure)
                    (
                        run_dir / f"{strategy}_{case_id}_t{rep}_FAILED.json"
                    ).write_text(json.dumps(failure, indent=2) + "\n")

    by_strategy_scores: dict[str, list[dict[str, Any]]] = {}
    by_strategy_case: dict[str, dict[str, dict[str, Any]]] = {}
    for row in all_rows:
        by_strategy_scores.setdefault(row["strategy"], []).append(row["score"])
        # Majority-friendly: keep last trial per case for comparative map; also store all.
        by_strategy_case.setdefault(row["strategy"], {})[row["case_id"]] = row["score"]

    efficiency = {
        strategy: efficiency_summary([r for r in all_rows if r["strategy"] == strategy])
        for strategy in strategies
    }
    hybrid_rows = [r for r in all_rows if r["strategy"] == "I"]
    hybrid_summary = hybrid_routing_summary(hybrid_rows) if hybrid_rows else None

    summary: dict[str, Any] = {
        "status": "COMPLETED" if not incomplete else "COMPLETED_WITH_FAILURES",
        "run_id": run_id,
        "timestamp": datetime.now(UTC).isoformat(),
        "git": facts,
        "dataset_version": DATASET_VERSION,
        "dataset_hash": d_hash,
        "historical_live_run_preserved": HISTORICAL_LIVE_RUN,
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
        "hybrid_routing": hybrid_summary,
        "failure_class_counts": failure_class_counts,
        "total_cells": len(all_rows),
        "incomplete_or_failed": incomplete,
        "results_dir": str(run_dir),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (RESULTS_ROOT / "LATEST").write_text(run_id + "\n")
    print(
        json.dumps(
            {
                "status": summary["status"],
                "run_id": run_id,
                "scorecards": summary["scorecards"],
                "hybrid_routing": hybrid_summary,
            },
            indent=2,
        )
    )
    return 0 if summary["status"] == "COMPLETED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
