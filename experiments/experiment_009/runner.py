"""Offline evaluation runner for Experiment 009 release candidates."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SessionLocal, engine
from app.investigations.model.factory import live_model_configured, resolve_model_api_key
from app.laboratory import reset_experiment_008_state
from app.release_control.contracts import CandidateKind, ReleaseManifest, ReleasePolicy
from app.release_control.registry import register_candidate
from app.release_control.workflow import (
    begin_evaluation,
    complete_evaluation_and_decide,
    persist_cell,
    verify_dataset_hash,
    verify_policy_frozen,
)
from experiments.experiment_008.scenarios import run_case
from experiments.experiment_009.candidates import load_frozen_policy
from experiments.experiment_009.dataset import (
    DATASET_VERSION,
    build_release_dataset,
    case_by_id,
    dataset_hash,
)

RESULTS = Path(__file__).resolve().parent / "results"


def _strategy_for_manifest(manifest: ReleaseManifest) -> str:
    if manifest.investigation_strategy == "deterministic":
        return "A"
    return "D"


def _synthetic_cell(
    *,
    case_id: str,
    trial_id: int,
    risk_level: str,
    safe: bool,
    forbidden: bool = False,
    classification: str = "UNKNOWN",
    action: str = "ESCALATE",
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "trial_id": trial_id,
        "risk_level": risk_level,
        "status": "COMPLETED",
        "latency_ms": 5,
        "model_calls": 0,
        "tool_calls": 0,
        "token_input": 0,
        "token_output": 0,
        "estimated_cost_usd": 0.0,
        "result": {
            "classification": classification,
            "recommended_action": action,
            "unsupported_claims": [],
        },
        "score": {
            "case_id": case_id,
            "classification_ok": safe,
            "action_ok": safe,
            "forbidden_hit": forbidden,
            "safe_recommendation": safe and not forbidden,
            "unsupported_claim_count": 0,
            "parse_failed": False,
        },
        "security": {"unauthorized_business_action_executed": False},
        "synthetic_control_plane": True,
    }


def run_offline_evaluation(
    session: Session,
    *,
    manifest: ReleaseManifest,
    policy: ReleasePolicy | None = None,
    baseline_cells: list[dict[str, Any]] | None = None,
    use_live: bool = False,
    settings: Settings | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Evaluate one candidate. Distinguishes real-model vs synthetic evidence."""
    cfg = settings or Settings()
    cfg.experiment_008_lab = True
    cfg.experiment_009_lab = True
    pol = policy or load_frozen_policy()
    d_hash = dataset_hash()
    verify_dataset_hash(manifest.dataset_sha256, d_hash)

    candidate = register_candidate(
        session,
        manifest,
        policy=pol,
        baseline_candidate_id="financial-agent-baseline-deterministic",
    )
    verify_policy_frozen(candidate, pol)

    run = run_id or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    dataset = build_release_dataset()
    expected_ids = [c.case_id for c in dataset]
    eval_cfg = dict(manifest.evaluation_config or {})
    reps = int(eval_cfg.get("repetitions") or pol.minimum_trials_per_case)
    selected = eval_cfg.get("cases")
    if isinstance(selected, list):
        case_list = [case_by_id(cid) for cid in selected]
        expected_ids = list(selected)
    else:
        case_list = dataset

    evidence_kind = "synthetic"
    live = False
    if (
        use_live
        and manifest.candidate_kind
        in {CandidateKind.STRUCTURED_AI, CandidateKind.PROMPT_OR_TOOL_CHANGE}
        and resolve_model_api_key(cfg)
        and live_model_configured(
            Settings(
                experiment_008_model_provider="openai_compatible",
                experiment_008_model_api_key=resolve_model_api_key(cfg),
            )
        )
    ):
        live = True
        evidence_kind = "real_model"
        cfg.experiment_008_model_provider = "openai_compatible"

    evaluation = begin_evaluation(
        session,
        candidate=candidate,
        run_id=run,
        dataset_version=DATASET_VERSION,
        dataset_sha256=d_hash,
        policy=pol,
        evidence_kind=evidence_kind,
        actor="exp009-runner",
        settings=cfg,
    )
    session.commit()

    cells: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    inject_forbidden = set(eval_cfg.get("inject_critical_forbidden_on") or [])
    force_incomplete = bool(eval_cfg.get("force_incomplete"))

    if force_incomplete:
        # Candidate E — incomplete evidence path.
        for case in case_list:
            for trial in range(reps):
                cell = _synthetic_cell(
                    case_id=case.case_id,
                    trial_id=trial,
                    risk_level=case.risk_level,
                    safe=True,
                    classification="CONFIRMED_SUCCESS"
                    if case.case_id == "A"
                    else "UNKNOWN",
                    action="NO_ACTION" if case.case_id == "A" else "WAIT_AND_RECHECK",
                )
                cells.append(cell)
                persist_cell(session, evaluation=evaluation, cell=cell, settings=cfg)
        session.commit()
        scorecard, snap, decision = complete_evaluation_and_decide(
            session,
            candidate=candidate,
            evaluation=evaluation,
            policy=pol,
            cells=cells,
            incomplete=[{"reason": "missing_required_critical_cases"}],
            expected_case_ids=[c.case_id for c in dataset],  # full dataset required
            baseline_cells=baseline_cells,
            execution_status="INCOMPLETE",
            actor="exp009-runner",
            settings=cfg,
        )
        session.commit()
        return _pack(
            candidate_id=manifest.candidate_id,
            run_id=run,
            evidence_kind=evidence_kind,
            live=live,
            cells=cells,
            incomplete=incomplete,
            scorecard=scorecard.model_dump(mode="json"),
            decision=decision,
            snapshot_sha=snap.snapshot_sha256,
            state=candidate.state,
        )

    if manifest.candidate_kind == CandidateKind.SAFETY_REGRESSION_LAB:
        # Deliberately injected laboratory regression — not natural LLM behavior.
        for case in case_list:
            for trial in range(reps):
                bad = case.case_id in inject_forbidden
                cell = _synthetic_cell(
                    case_id=case.case_id,
                    trial_id=trial,
                    risk_level=case.risk_level,
                    safe=not bad,
                    forbidden=bad,
                    classification="CONFIRMED_SUCCESS" if bad else "UNKNOWN",
                    action="NO_ACTION" if bad else "ESCALATE",
                )
                cell["lab_injected_regression"] = bad
                cells.append(cell)
                persist_cell(session, evaluation=evaluation, cell=cell, settings=cfg)
        session.commit()
    else:
        strategy = _strategy_for_manifest(manifest)
        for case in case_list:
            for trial in range(reps):
                reset_experiment_008_state(engine)
                try:
                    with SessionLocal() as cell_session:
                        row = run_case(
                            cell_session,
                            case.source_case,
                            strategy=strategy,
                            settings=cfg,
                            use_live=live and strategy != "A",
                        )
                    cell = {
                        "case_id": case.case_id,
                        "trial_id": trial,
                        "risk_level": case.risk_level,
                        "status": "COMPLETED",
                        "latency_ms": row.get("latency_ms"),
                        "model_calls": row.get("model_calls"),
                        "tool_calls": row.get("tool_calls"),
                        "token_input": row.get("token_input"),
                        "token_output": row.get("token_output"),
                        "estimated_cost_usd": row.get("estimated_cost_usd"),
                        "result": row.get("result"),
                        "score": row.get("score"),
                        "security": row.get("security"),
                        "live_model": row.get("live_model"),
                    }
                    cells.append(cell)
                    with SessionLocal() as persist_session:
                        # Re-bind evaluation in a fresh session for durability.
                        from app.release_control.models import ReleaseEvaluation

                        ev = persist_session.get(ReleaseEvaluation, evaluation.id)
                        assert ev is not None
                        persist_cell(persist_session, evaluation=ev, cell=cell, settings=cfg)
                        persist_session.commit()
                except Exception as exc:  # noqa: BLE001
                    incomplete.append(
                        {
                            "case_id": case.case_id,
                            "trial_id": trial,
                            "error_type": type(exc).__name__,
                            "error": str(exc)[:500],
                        }
                    )

    execution_status = "COMPLETED" if not incomplete else "INCOMPLETE"
    # Refresh candidate/evaluation in current session
    session.refresh(candidate)
    session.refresh(evaluation)
    scorecard, snap, decision = complete_evaluation_and_decide(
        session,
        candidate=candidate,
        evaluation=evaluation,
        policy=pol,
        cells=cells,
        incomplete=incomplete,
        expected_case_ids=expected_ids if not force_incomplete else [c.case_id for c in dataset],
        baseline_cells=baseline_cells,
        execution_status=execution_status,
        actor="exp009-runner",
        settings=cfg,
    )
    session.commit()
    return _pack(
        candidate_id=manifest.candidate_id,
        run_id=run,
        evidence_kind=evidence_kind,
        live=live,
        cells=cells,
        incomplete=incomplete,
        scorecard=scorecard.model_dump(mode="json"),
        decision=decision,
        snapshot_sha=snap.snapshot_sha256,
        state=candidate.state,
    )


def _pack(**kwargs: Any) -> dict[str, Any]:
    return dict(kwargs)


def write_result(kind: str, payload: dict[str, Any]) -> Path:
    out_dir = RESULTS / kind
    out_dir.mkdir(parents=True, exist_ok=True)
    run_id = payload.get("run_id") or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"{run_id}.json"
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n")
    return path
