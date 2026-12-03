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
