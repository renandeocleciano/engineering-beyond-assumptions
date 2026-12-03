from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from consumer.settings import ConsumerSettings

_settings = ConsumerSettings()
engine = create_engine(_settings.consumer_database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(engine)


class ConsumerBase(DeclarativeBase):
    pass


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session
