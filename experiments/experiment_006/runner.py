"""Orchestrate Experiment 006 matrix runs and persist evidence."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from experiments.experiment_006.scenarios import SCENARIO_RUNNERS, run_scenario

ROOT = Path(__file__).resolve().parents[2]
RESULTS = Path(__file__).resolve().parent / "results"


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
        "status_porcelain": status,
    }


def save_result(payload: dict[str, Any], *, folder: str = "matrix") -> Path:
    target = RESULTS / folder
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{payload['scenario']}-{payload['run_id']}.json"
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def execute_matrix(
    *,
    scenarios: list[str] | None = None,
    repetitions: int = 3,
    folder: str = "matrix",
) -> list[dict[str, Any]]:
    selected = scenarios or list(SCENARIO_RUNNERS)
    facts = git_facts()
    outputs: list[dict[str, Any]] = []
    for name in selected:
        for rep in range(1, repetitions + 1):
            result = run_scenario(name, repetition=rep)
            payload = {
                "experiment": "006",
                "run_id": result.evidence.get("run_id") or f"{name}-{uuid4().hex[:8]}",
                "scenario": result.scenario,
                "strategy": result.strategy,
                "ok": result.ok,
                "repetition": rep,
                "recorded_at": datetime.now(UTC).isoformat(),
                **facts,
                "evidence": result.evidence,
                "business_transitions_committed": result.evidence.get("payment_status")
                == "SUCCEEDED"
                or result.evidence.get("succeeded_payments"),
                "outbox_events_committed": result.evidence.get("outbox_status") is not None
                or result.evidence.get("outbox_events"),
                "publish_attempts": result.evidence.get("publish_attempt_rows"),
                "publisher_confirms": result.evidence.get("publisher_confirms"),
                "unique_events_delivered": result.evidence.get("processed_present"),
                "total_deliveries": result.evidence.get("total_deliveries"),
                "redeliveries": result.evidence.get("redeliveries"),
                "consumer_effects_committed": result.evidence.get(
                    "effect_after_redelivery", result.evidence.get("projections")
                ),
                "duplicate_business_effects": result.evidence.get("duplicate_effect"),
                "unresolved_events": result.evidence.get("unresolved_outbox_event_ids"),
                "dlq_messages": result.evidence.get("dlq_count")
                or result.evidence.get("dlq_messages"),
                "end_to_end_latency_ms": result.evidence.get("recovery_seconds"),
                "financial_invariant_violations": result.evidence.get(
                    "financial_invariant_violations"
                ),
            }
            path = save_result(payload, folder=folder)
            payload["result_path"] = str(path)
            outputs.append(payload)
            print(
                f"scenario={result.scenario} rep={rep} ok={result.ok} path={path}",
                flush=True,
            )
    summary = {
        "experiment": "006",
        "recorded_at": datetime.now(UTC).isoformat(),
        "scenarios": selected,
        "repetitions": repetitions,
        "passed": sum(1 for row in outputs if row["ok"]),
        "failed": sum(1 for row in outputs if not row["ok"]),
        "results": [
            {"scenario": row["scenario"], "repetition": row["repetition"], "ok": row["ok"]}
            for row in outputs
        ],
    }
    summary_path = RESULTS / folder / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Experiment 006 scenario matrix")
    parser.add_argument("--scenarios", default="A,B,C,D,E,F,G,H,I")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--folder", default="matrix")
    args = parser.parse_args()
    names = [part.strip().upper() for part in args.scenarios.split(",") if part.strip()]
    execute_matrix(scenarios=names, repetitions=args.repetitions, folder=args.folder)


if __name__ == "__main__":
    main()
