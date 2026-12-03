"""Shared RabbitMQ topology names (broker-side declaration lives in experiment_006)."""

EXCHANGE_NAME = "payments.events"
DLX_EXCHANGE_NAME = "payments.events.dlx"
QUEUE_NAME = "payments.succeeded"
DLQ_NAME = "payments.succeeded.dlq"
ROUTING_KEY_PAYMENT_SUCCEEDED = "payment.succeeded"
ROUTING_KEY_DLQ = "payment.succeeded.dlq"
QUEUE_TYPE = "classic"
