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

    # Experiment 005 — external provider uncertainty.
    experiment_005_lab: bool = False
    provider_base_url: str = "http://127.0.0.1:8001"
    provider_http_timeout_s: float = 0.15
    payment_reconcile_backoff_ms: float = 100.0
    payment_reconcile_max_attempts: int = 5
    # Default recovery when the client omits recovery_strategy.
    payment_default_recovery_strategy: str = "conservative"

    # Experiment 006 — transactional outbox + RabbitMQ.
    experiment_006_lab: bool = False
    # outbox | direct (direct is laboratory-only dual-write after commit)
    payment_publication_mode: str = "outbox"
    rabbitmq_url: str = "amqp://guest:guest@127.0.0.1:5672/"
    consumer_database_url: str = (
        "postgresql+psycopg://experiments:experiments@localhost:5434/experiments_consumer"
    )
    outbox_relay_batch_size: int = 10
    outbox_claim_lease_ms: float = 5_000.0
    outbox_publish_max_attempts: int = 8
    rabbitmq_prefetch: int = 10
    # empty | AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH | AFTER_OUTBOX_COMMIT | ...
    experiment_006_crash_after: str = ""
    experiment_006_crash_event_id: str = ""
    experiment_006_run_id: str = ""

    # Experiment 007 — recovery policies / circuit breakers / durable replay.
    experiment_007_lab: bool = False
    experiment_007_crash_after: str = ""
    experiment_007_crash_event_id: str = ""
    experiment_007_run_id: str = ""
    downstream_base_url: str = "http://127.0.0.1:8002"
    downstream_database_url: str = (
        "postgresql+psycopg://experiments:experiments@localhost:5434/experiments_downstream"
    )
