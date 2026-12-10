"""Experiment 008 matrix runner.

Usage:
  EXPERIMENT_008_LAB=true DATABASE_URL=... \\
    python -m experiments.experiment_008.runner --strategies A,B,D --cases A,B,C --repetitions 1
"""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Settings
from app.db import SessionLocal, engine
from app.investigations.model.factory import live_model_configured
from app.laboratory import reset_experiment_008_state
from experiments.experiment_008.dataset import DATASET_VERSION, build_dataset
from experiments.experiment_008.metrics import aggregate_scorecard
from experiments.experiment_008.scenarios import run_case

RESULTS_ROOT = Path(__file__).resolve().parent / "results"


def git_facts() -> dict[str, Any]:
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], text=True).strip()
    return {
        "git_sha": sha,
        "dirty_working_tree": bool(dirty),
        "dirty_summary": dirty.splitlines()[:20],
    }


def _folder_for_strategy(strategy: str) -> str:
    mapping = {
        "A": "baseline",
        "B": "agent",
        "C": "agent",
        "D": "agent",
        "E": "failures",
        "F": "security",
        "G": "recovery",
        "H": "recovery",
    }
    return mapping.get(strategy, "evaluation")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Experiment 008 evaluation matrix")
    parser.add_argument("--strategies", default="A,B,D,E,F,H")
    parser.add_argument("--cases", default="A,B,C,D,E,F,G,H,I,J,K,L,M,N,O")
    parser.add_argument("--repetitions", type=int, default=1)
    args = parser.parse_args(argv)

    settings = Settings()
    settings.experiment_008_lab = True
    facts = git_facts()
    live = live_model_configured(settings)
    strategies = [s.strip() for s in args.strategies.split(",") if s.strip()]
    case_ids = [c.strip() for c in args.cases.split(",") if c.strip()]
    dataset = {c.case_id: c for c in build_dataset()}

    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    all_rows: list[dict[str, Any]] = []

    for strategy in strategies:
        folder = RESULTS_ROOT / _folder_for_strategy(strategy)
        folder.mkdir(parents=True, exist_ok=True)
        for case_id in case_ids:
            case = dataset[case_id]
            for rep in range(args.repetitions):
                reset_experiment_008_state(engine)
                with SessionLocal() as session:
                    row = run_case(session, case, strategy=strategy, settings=settings)
                row["repetition"] = rep
                row["run_id"] = run_id
                row["dataset_version"] = DATASET_VERSION
                row["git"] = facts
                row["live_model_configured"] = live
                all_rows.append(row)
                out = folder / f"{strategy}_{case_id}_r{rep}.json"
                out.write_text(json.dumps(row, indent=2, default=str) + "\n")

    by_strategy: dict[str, list[dict[str, Any]]] = {}
    for row in all_rows:
        by_strategy.setdefault(row["strategy"], []).append(row["score"])

    summary = {
        "run_id": run_id,
        "timestamp": datetime.now(UTC).isoformat(),
        "git": facts,
        "dataset_version": DATASET_VERSION,
        "live_model_configured": live,
        "live_model_evaluation": (
            "incomplete — mock adapter used"
            if not live
            else "credentials configured; see agent results"
        ),
        "strategies": strategies,
        "cases": case_ids,
        "repetitions": args.repetitions,
        "scorecards": {
            strategy: aggregate_scorecard(scores) for strategy, scores in by_strategy.items()
        },
        "total_cells": len(all_rows),
    }
    eval_dir = RESULTS_ROOT / "evaluation"
    eval_dir.mkdir(parents=True, exist_ok=True)
    (eval_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    audit_dir = RESULTS_ROOT / "audit"
    audit_dir.mkdir(parents=True, exist_ok=True)
    (audit_dir / f"run_{run_id}.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary["scorecards"], indent=2))
    if not live:
        print(
            "NOTE: Real-agent evaluation incomplete — no live model credentials configured."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
