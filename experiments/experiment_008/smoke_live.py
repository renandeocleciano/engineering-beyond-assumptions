"""Minimal live-model connectivity and tool-schema smoke test.

Exits non-zero with an explicit blocker when credentials are absent.
Never substitutes mock results.
Does not log API keys or Authorization headers.
"""

from __future__ import annotations

import json
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Settings
from app.investigations.agent import TOOL_SCHEMAS
from app.investigations.model.base import ModelMessage
from app.investigations.model.factory import build_model_adapter, prepare_live_settings


def run_smoke() -> dict[str, Any]:
    started = datetime.now(UTC).isoformat()
    report: dict[str, Any] = {
        "smoke": "live_model_connectivity",
        "started_at": started,
        "status": "BLOCKED",
        "checks": {},
    }
    try:
        settings = prepare_live_settings(Settings())
    except RuntimeError as exc:
        report["blocker"] = str(exc)
        report["completed_at"] = datetime.now(UTC).isoformat()
        return report

    report["model_provider"] = settings.experiment_008_model_provider
    report["model_identifier"] = settings.experiment_008_model_identifier
    report["model_base_url"] = settings.experiment_008_model_base_url
    # Never include API key.

    adapter = build_model_adapter(settings, force_mock=False)
    report["adapter_class"] = type(adapter).__name__

    try:
        # 1) Structured completion with tool schemas available.
        response = adapter.complete(
            [
                ModelMessage(
                    role="system",
                    content=(
                        "You are a smoke-test assistant. Call get_payment once with "
                        "payment_id=00000000-0000-4000-8000-000000000001 then stop."
                    ),
                ),
                ModelMessage(role="user", content="Begin smoke tool call."),
            ],
            tools=TOOL_SCHEMAS,
            temperature=0.0,
            max_output_tokens=256,
            timeout_s=settings.experiment_008_model_timeout_s,
        )
        report["checks"]["model_call_ok"] = True
        report["checks"]["has_tool_calls_or_content"] = bool(
            response.tool_calls or response.content
        )
        report["checks"]["usage_input_tokens"] = response.usage.input_tokens
        report["checks"]["usage_output_tokens"] = response.usage.output_tokens
        report["checks"]["estimated_cost_usd"] = response.usage.estimated_cost_usd
        report["checks"]["measured_cost_usd"] = response.usage.measured_cost_usd
        report["checks"]["tool_call_names"] = [tc.name for tc in response.tool_calls]
        if response.tool_calls:
            tc = response.tool_calls[0]
            report["checks"]["tool_arguments_dict"] = isinstance(tc.arguments, dict)
            # Argument validation happens in the gateway; here we only check shape.
            report["checks"]["structured_tool_call"] = bool(tc.name)
        report["status"] = "OK"
    except Exception as exc:  # noqa: BLE001 — smoke must capture provider errors
        report["status"] = "FAILED"
        report["error_type"] = type(exc).__name__
        report["error"] = str(exc)
        report["traceback"] = traceback.format_exc(limit=5)
        # Ensure no Authorization header leaked into error strings.
        if "Bearer " in report["error"]:
            report["error"] = "[redacted provider error]"
            report["traceback"] = "[redacted]"

    report["completed_at"] = datetime.now(UTC).isoformat()
    return report


def main() -> int:
    out_dir = Path(__file__).resolve().parent / "results" / "live"
    out_dir.mkdir(parents=True, exist_ok=True)
    report = run_smoke()
    path = out_dir / "smoke.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in ("status", "blocker", "error_type") if k in report}))
    if report["status"] == "BLOCKED":
        return 2
    if report["status"] != "OK":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
