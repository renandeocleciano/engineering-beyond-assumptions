from pydantic_settings import BaseSettings, SettingsConfigDict


class ConsumerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    consumer_database_url: str = (
        "postgresql+psycopg://experiments:experiments@localhost:5434/experiments_consumer"
    )
    rabbitmq_url: str = "amqp://guest:guest@127.0.0.1:5672/"
    rabbitmq_prefetch: int = 10
    # safe | unsafe (unsafe is laboratory-only: no durable dedupe)
    consumer_mode: str = "safe"
    experiment_006_lab: bool = False
    experiment_006_crash_after: str = ""
    experiment_006_crash_event_id: str = ""
    experiment_006_run_id: str = ""
    consumer_max_delivery_attempts: int = 5
    consumer_owner: str = "consumer-1"

    # Experiment 007
    experiment_007_lab: bool = False
    experiment_007_run_id: str = ""
    experiment_007_crash_after: str = ""
    experiment_007_crash_event_id: str = ""
    # projection_only | downstream (Exp006 compatibility vs Exp007)
    consumer_pipeline: str = "projection_only"
    # immediate_retry | backoff | breaker | breaker_budget | controlled
    recovery_strategy: str = "backoff"
    downstream_base_url: str = "http://127.0.0.1:8002"
    downstream_http_timeout_s: float = 0.15
    retry_base_delay_ms: float = 20.0
    retry_max_delay_ms: float = 500.0
    retry_max_attempts: int = 8
    retry_deadline_ms: float = 10_000.0
    retry_jitter_seed: int = 7
    breaker_failure_threshold: float = 0.5
    breaker_minimum_requests: int = 5
    breaker_window_seconds: float = 5.0
    breaker_open_seconds: float = 0.4
    breaker_half_open_max_probes: int = 1
    coordinated_probes: bool = False
    global_retry_budget: int = 10_000
    per_op_retry_budget: int = 8
    # bulkhead slots
    bulkhead_fresh: int = 4
    bulkhead_retry: int = 2
    bulkhead_replay: int = 1
    bulkhead_probe: int = 1
    enforce_aggregate_order: bool = False
    # Laboratory: after durable park of permanent failures, reject→DLX instead of ACK.
    consumer_dlq_after_park: bool = False
    # Prefetch for corrected multi-worker half-open cells (keep small to share work).
    # Inherited rabbitmq_prefetch remains the knob; default left unchanged.
