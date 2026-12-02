from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    provider_database_url: str = (
        "postgresql+psycopg://experiments:experiments@localhost:5434/experiments_provider"
    )
    provider_lab: bool = False
    # off | normal | lose_response | delay_before_commit | delayed_visibility |
    # fail_before_commit | provider_idempotent
    provider_fault_mode: str = "normal"
    provider_fault_delay_ms: float = 300.0
    provider_visibility_delay_ms: float = 500.0
    provider_client_timeout_s: float = 0.15
    # When true, same idempotency key + matching fingerprint does not create a new charge.
    provider_enforce_idempotency: bool = False
