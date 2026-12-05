"""Run Exp007 corrected evidence cells into results/corrected/ (does not touch matrix/)."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from experiments.experiment_007.corrected_scenarios import (
    CORRECTED_RUNNERS,
    run_corrected_scenario,
)

ROOT = Path(__file__).resolve().parents[2]
RESULTS = Path(__file__).resolve().parent / "results" / "corrected"


def git_facts() -> dict[str, Any]:
    def _run(args: list[str]) -> str:
        try:
            return subprocess.check_output(args, cwd=ROOT, text=True).strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            return "unavailable"

    status = _run(["git", "status", "--porcelain"])
    return {
        "git_sha": _run(["git", "rev-parse", "HEAD"]),
        "working_tree_dirty": bool(status),
        "status_porcelain": status[:2000],
    }


def save_result(payload: dict[str, Any]) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{payload['scenario']}-{payload['run_id']}.json"
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    return path


def execute_corrected(
    *,
    scenarios: list[str] | None = None,
    repetitions: int = 3,
) -> list[dict[str, Any]]:
    selected = scenarios or list(CORRECTED_RUNNERS)
    facts = git_facts()
    outputs: list[dict[str, Any]] = []
    for name in selected:
        for rep in range(1, repetitions + 1):
            result = run_corrected_scenario(name, repetition=rep)
            payload = {
                "experiment": "007",
                "evidence_set": "corrected",
                "run_id": result.evidence.get("run_id") or f"{name}-{uuid4().hex[:8]}",
                "scenario": result.scenario,
                "strategy": result.strategy,
                "ok": result.ok,
                "repetition": rep,
                "recorded_at": datetime.now(UTC).isoformat(),
                "supplements": result.supplements,
                "supersedes": result.supersedes,
                **facts,
                "evidence": result.evidence,
                "logical_operations_offered": result.evidence.get("logical_operations_offered"),
                "logical_operations_completed": result.evidence.get(
                    "logical_operations_completed"
                ),
                "logical_operations_unresolved": result.evidence.get(
                    "logical_operations_unresolved"
                ),
                "downstream_http_attempts": result.evidence.get("downstream_http_attempts"),
                "attempt_amplification": result.evidence.get("attempt_amplification"),
                "maximum_downstream_concurrency": result.evidence.get(
                    "maximum_downstream_concurrency"
                ),
                "duplicate_business_effects": result.evidence.get("duplicate_business_effects"),
                "time_to_first_completion_ms": result.evidence.get(
                    "time_to_first_completion_ms"
                ),
                "time_to_sustained_completion_ms": result.evidence.get(
                    "time_to_sustained_completion_ms"
                ),
                "dlq_count": result.evidence.get("dlq_count"),
                "reconciliation_status": result.evidence.get("reconciliation_status"),
            }
            path = save_result(payload)
            payload["result_path"] = str(path)
            outputs.append(payload)
            print(
                f"corrected scenario={result.scenario} rep={rep} ok={result.ok} "
                f"completed={payload.get('logical_operations_completed')} "
                f"peak={payload.get('maximum_downstream_concurrency')} path={path}",
                flush=True,
            )
    summary = {
        "experiment": "007",
        "evidence_set": "corrected",
        "recorded_at": datetime.now(UTC).isoformat(),
        "scenarios": selected,
        "repetitions": repetitions,
        "passed": sum(1 for row in outputs if row["ok"]),
        "failed": sum(1 for row in outputs if not row["ok"]),
        "note": (
            "Supplements historical results/matrix/; does not overwrite original A–H cells."
        ),
        "results": [
            {
                "scenario": row["scenario"],
                "repetition": row["repetition"],
                "ok": row["ok"],
                "completed": row.get("logical_operations_completed"),
                "peak_concurrency": row.get("maximum_downstream_concurrency"),
                "amplification": row.get("attempt_amplification"),
            }
            for row in outputs
        ],
    }
    (RESULTS / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Experiment 007 corrected evidence cells")
    parser.add_argument("--scenarios", default="G,H,R,D,U")
    parser.add_argument("--repetitions", type=int, default=3)
    args = parser.parse_args()
    names = [part.strip().upper() for part in args.scenarios.split(",") if part.strip()]
    execute_corrected(scenarios=names, repetitions=args.repetitions)


if __name__ == "__main__":
    main()
