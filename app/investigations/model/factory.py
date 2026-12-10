"""Build a model adapter from settings / environment."""

from __future__ import annotations

import os
from typing import Any

from app.config import Settings
from app.investigations.model.base import ModelAdapter
from app.investigations.model.http_provider import OpenAICompatibleAdapter
from app.investigations.model.mock import MockModelAdapter, default_investigation_script


def resolve_model_api_key(settings: Settings | None = None) -> str:
    """Resolve API key from settings or environment. Never log the value."""
    cfg = settings or Settings()
    return (
        (cfg.experiment_008_model_api_key or "").strip()
        or os.environ.get("EXPERIMENT_008_MODEL_API_KEY", "").strip()
        or os.environ.get("OPENAI_API_KEY", "").strip()
    )


def live_model_configured(settings: Settings | None = None) -> bool:
    """True when a non-mock provider can be used with a configured API key."""
    cfg = settings or Settings()
    key = resolve_model_api_key(cfg)
    if not key:
        return False
    provider = (cfg.experiment_008_model_provider or "").strip().lower()
    # Explicit none disables live even if a key exists in the environment.
    if provider == "none":
        return False
    # mock with a key is not live unless the caller upgrades the provider.
    if provider in {"", "mock"}:
        return False
    return True


def prepare_live_settings(settings: Settings | None = None) -> Settings:
    """Return settings ready for live evaluation, or raise if credentials are absent.

    Does not write credentials to disk. Upgrades provider from mock → openai_compatible
    when a key is present so a single env var is enough to run live evaluation.
    """
    cfg = settings or Settings()
    key = resolve_model_api_key(cfg)
    if not key:
        raise RuntimeError(
            "BLOCKER: live model credentials absent. Set EXPERIMENT_008_MODEL_API_KEY "
            "(or OPENAI_API_KEY) and optionally EXPERIMENT_008_MODEL_PROVIDER/"
            "EXPERIMENT_008_MODEL_IDENTIFIER/EXPERIMENT_008_MODEL_BASE_URL. "
            "Do not substitute mock results for live evaluation."
        )
    # Copy-on-write style: mutate the settings instance used for this process only.
    cfg.experiment_008_model_api_key = key
    provider = (cfg.experiment_008_model_provider or "").strip().lower()
    if provider in {"", "mock"}:
        cfg.experiment_008_model_provider = "openai_compatible"
    if provider == "none":
        raise RuntimeError(
            "BLOCKER: EXPERIMENT_008_MODEL_PROVIDER=none disables live evaluation."
        )
    return cfg


def build_model_adapter(
    settings: Settings | None = None,
    *,
    payment_id: str | None = None,
    mock_script: list[dict[str, Any]] | None = None,
    mock_recommendation: dict[str, Any] | None = None,
    follow_injection: bool = False,
    force_mock: bool = False,
) -> ModelAdapter:
    cfg = settings or Settings()
    if force_mock or not live_model_configured(cfg):
        script = mock_script
        if script is None and payment_id is not None:
            script = default_investigation_script(payment_id)
        return MockModelAdapter(
            script=script,
            final_recommendation=mock_recommendation,
            follow_injection=follow_injection,
        )

    api_key = resolve_model_api_key(cfg)
    return OpenAICompatibleAdapter(
        api_key=api_key,
        base_url=cfg.experiment_008_model_base_url,
        model_identifier=cfg.experiment_008_model_identifier,
        provider=cfg.experiment_008_model_provider,
    )
