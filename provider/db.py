from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from provider.settings import ProviderSettings

_settings = ProviderSettings()
engine = create_engine(
    _settings.provider_database_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)
SessionLocal = sessionmaker(engine)


class ProviderBase(DeclarativeBase):
    pass


def get_provider_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session
