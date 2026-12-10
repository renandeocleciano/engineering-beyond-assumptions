"""Live evaluation gate — credentials required; mock never substitutes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import Settings
from app.investigations.model.factory import (
    build_model_adapter,
    live_model_configured,
    prepare_live_settings,
    resolve_model_api_key,
)
from app.investigations.model.mock import MockModelAdapter
from experiments.experiment_008.live_runner import main as live_main
from experiments.experiment_008.smoke_live import run_smoke


def test_resolve_key_absent_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXPERIMENT_008_MODEL_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    settings = Settings(experiment_008_model_api_key="")
    assert resolve_model_api_key(settings) == ""
    assert live_model_configured(settings) is False


def test_prepare_live_settings_blocks_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXPERIMENT_008_MODEL_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="BLOCKER"):
        prepare_live_settings(Settings(experiment_008_model_api_key=""))


def test_prepare_live_settings_upgrades_mock_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPERIMENT_008_MODEL_API_KEY", "sk-test-not-real")
    cfg = prepare_live_settings(Settings(experiment_008_model_provider="mock"))
    assert cfg.experiment_008_model_provider == "openai_compatible"
    assert live_model_configured(cfg) is True
    adapter = build_model_adapter(cfg, force_mock=False)
    assert not isinstance(adapter, MockModelAdapter)


def test_build_adapter_force_mock_even_with_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPERIMENT_008_MODEL_API_KEY", "sk-test-not-real")
    cfg = prepare_live_settings(Settings())
    adapter = build_model_adapter(cfg, force_mock=True, payment_id="x")
    assert isinstance(adapter, MockModelAdapter)


def test_smoke_blocked_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXPERIMENT_008_MODEL_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    report = run_smoke()
    assert report["status"] == "BLOCKED"
    assert "BLOCKER" in report["blocker"]


def test_live_runner_writes_blocker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("EXPERIMENT_008_MODEL_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    # Point RESULTS_LIVE via chdir into package? live_runner uses module path — ok.
    code = live_main([])
    assert code == 2
    blocker = (
        Path(__file__).resolve().parents[1]
        / "experiments"
        / "experiment_008"
        / "results"
        / "live"
        / "BLOCKER.json"
    )
    assert blocker.exists()
    payload = json.loads(blocker.read_text())
    assert payload["status"] == "BLOCKED"
    assert "credentials" in payload["reason"].lower() or "BLOCKER" in payload["reason"]
