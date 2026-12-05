from __future__ import annotations

from downstream.db import DownstreamBase, engine
from downstream.models import DownstreamHttpAttempt, DownstreamOperation  # noqa: F401


def main() -> None:
    DownstreamBase.metadata.create_all(engine)
    print("downstream schema ready")


if __name__ == "__main__":
    main()
