"""Capacity calibration helper for Experiment 004 (separate from comparison cells)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from experiments.experiment_004.benchmark import build_arg_parser, run_cell


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--rates", default="5,10,20,40")
    parser.add_argument("--duration-s", type=float, default=3.0)
    parser.add_argument("--warmup-s", type=float, default=0.5)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--attempt-timeout-s", type=float, default=1.0)
    args = parser.parse_args()
    rates = [float(item) for item in args.rates.split(",") if item.strip()]
    args.output_dir.mkdir(parents=True, exist_ok=True)
    summary = []
    cell_parser = build_arg_parser()
    for rate in rates:
        ns = cell_parser.parse_args(
            [
                "--base-url",
                args.base_url,
                "--scenario",
                "calibration",
                "--workload",
                "independent",
                "--offered-rps",
                str(rate),
                "--warmup-s",
                str(args.warmup_s),
                "--duration-s",
                str(args.duration_s),
                "--recovery-s",
                "0.5",
                "--drain-timeout-s",
                "3.0",
                "--attempt-timeout-s",
                str(args.attempt_timeout_s),
                "--retry-policy",
                "none",
                "--admission-strategy",
                "off",
                "--seed",
                str(args.seed),
                "--repetition",
                "1",
                "--output",
                str(args.output_dir / f"calibrate-rps-{rate:g}.json"),
            ]
        )
        payload = asyncio.run(run_cell(ns))
        ns.output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        summary.append(
            {
                "offered_rps": rate,
                "completed": payload["logical_operations"]["completed"],
                "attempts": payload["attempts"]["total_attempts"],
                "error_timeouts": payload["attempts"]["timeouts"],
                "p99_ms": payload["attempts"]["http_wall_latency_ms"]["p99"],
                "violations": payload["financial_invariants"]["violations"],
                "server_commits": payload["database"]["cell"]["distinct_committed_transfer_ids"],
            }
        )
        print(json.dumps(summary[-1]))
    (args.output_dir / "calibration-summary.json").write_text(
        json.dumps(summary, indent=2) + "\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
