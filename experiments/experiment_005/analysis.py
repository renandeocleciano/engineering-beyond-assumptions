"""Aggregate Experiment 005 JSON evidence into a comparison table."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any


def load_results(directory: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        if path.name == "matrix-summary.json":
            continue
        rows.append(json.loads(path.read_text(encoding="utf-8")))
    return rows


def compare(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_scenario: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_scenario[str(row.get("scenario"))].append(row)

    summary: dict[str, Any] = {"scenarios": {}}
    for name, items in sorted(by_scenario.items()):
        dups = [int(item.get("duplicate_external_charges") or 0) for item in items]
        charges = [int(item.get("provider_committed_charges") or 0) for item in items]
        unknowns = [int(item.get("unknown_outcomes") or 0) for item in items]
        confirmed = [int(item.get("local_confirmed_payments") or 0) for item in items]
        summary["scenarios"][name] = {
            "repetitions": len(items),
            "strategy": items[0].get("strategy"),
            "duplicate_external_charges_min": min(dups) if dups else None,
            "duplicate_external_charges_max": max(dups) if dups else None,
            "provider_committed_charges_min": min(charges) if charges else None,
            "provider_committed_charges_max": max(charges) if charges else None,
            "unknown_outcomes_max": max(unknowns) if unknowns else None,
            "local_confirmed_payments_max": max(confirmed) if confirmed else None,
            "any_financial_violations": any(
                item.get("financial_invariant_violations") for item in items
            ),
        }
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)
    summary = compare(load_results(args.directory))
    text = json.dumps(summary, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
