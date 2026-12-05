from pydantic_settings import BaseSettings, SettingsConfigDict


class DownstreamSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    downstream_database_url: str = (
        "postgresql+psycopg://experiments:experiments@localhost:5434/experiments_downstream"
    )
    downstream_lab: bool = False
    # healthy | slow | unavailable | degraded | capacity_limited | recovering | commit_then_timeout
    downstream_fault_mode: str = "healthy"
    downstream_fault_seed: int = 42
    downstream_latency_ms: float = 0.0
    downstream_degraded_success_rate: float = 0.5
    downstream_max_concurrency: int = 8
    # reject | delay — capacity overflow policy
    downstream_capacity_policy: str = "reject"
    downstream_capacity_delay_ms: float = 50.0
    downstream_commit_timeout_delay_ms: float = 300.0
    # recovering phase capacity (temporary)
    downstream_recovering_capacity: int = 2
    # phase transition: set via lab control endpoint
    downstream_phase: str = "healthy"
