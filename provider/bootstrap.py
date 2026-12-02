"""Create provider tables in the isolated laboratory database."""

from __future__ import annotations

from provider.db import ProviderBase, engine
from provider.models import ProviderCharge  # noqa: F401


def main() -> None:
    ProviderBase.metadata.create_all(engine)
    print("provider schema ready")


if __name__ == "__main__":
    main()
