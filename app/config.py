from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str = "postgresql+psycopg://experiments:experiments@localhost:5434/experiments"

    # SQLAlchemy pool (Experiment 004 makes these explicit and configurable).
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_timeout: float = 30.0
    db_pool_recycle: int = 1800

    # Experiment 004 laboratory controls. Disabled unless experiment_004_lab is true.
    experiment_004_lab: bool = False
    experiment_004_admission: str = "off"  # off | bounded | bounded_wait
    experiment_004_max_inflight: int = 8
    experiment_004_queue_wait_ms: float = 50.0
    # off | before_db | session_created_before_checkout | holding_connection
    experiment_004_latency_mode: str = "off"
    experiment_004_latency_ms: float = 0.0
