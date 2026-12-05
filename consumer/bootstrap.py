"""Create consumer tables in the isolated laboratory database."""

from __future__ import annotations

from consumer.db import ConsumerBase, engine
from consumer.models import (  # noqa: F401
    ConsumerDeliveryMetric,
    CurrencyTotal,
    FinancialProjection,
    ProcessedEvent,
)
from consumer.retry_models import (  # noqa: F401
    AggregateGapBlock,
    ProbeLease,
    ReplayAuthorization,
    RetryWork,
)


def main() -> None:
    ConsumerBase.metadata.create_all(engine)
    print("consumer schema ready")


if __name__ == "__main__":
    main()
