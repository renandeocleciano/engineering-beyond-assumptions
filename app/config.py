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

    # Experiment 008 — AI-assisted financial investigation.
    experiment_008_lab: bool = False
    experiment_008_crash_after: str = ""
    experiment_008_crash_investigation_id: str = ""
    experiment_008_run_id: str = ""
    experiment_008_model_provider: str = "mock"  # mock | openai_compatible | none
    experiment_008_model_identifier: str = "gpt-4o-mini"
    experiment_008_model_base_url: str = "https://api.openai.com/v1"
    experiment_008_model_api_key: str = ""  # never commit real keys
    experiment_008_model_temperature: float = 0.0
    experiment_008_model_max_output_tokens: int = 1024
    experiment_008_model_timeout_s: float = 30.0
    experiment_008_max_tool_iterations: int = 8
    experiment_008_max_tool_calls: int = 20
    experiment_008_max_token_budget: int = 50_000
    experiment_008_approval_ttl_s: float = 300.0
    experiment_008_strict_evidence: bool = True
    # Remediation: schema-constrained finals + one bounded regeneration.
    experiment_008_structured_final: bool = True
    experiment_008_final_output_regeneration: bool = True
    experiment_008_max_final_regenerations: int = 1

    # Experiment 009 — AI release-control platform.
    experiment_009_lab: bool = False
    experiment_009_crash_after: str = ""
    experiment_009_crash_release_id: str = ""
    experiment_009_run_id: str = ""
    experiment_009_approval_ttl_s: float = 300.0

