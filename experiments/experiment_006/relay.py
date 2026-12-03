"""Outbox relay worker: claim → publish (confirm) → mark PUBLISHED."""

from __future__ import annotations

import argparse
import logging
import signal
from uuid import uuid4

from app.config import Settings
from app.db import SessionLocal
from app.outbox.faults import maybe_lab_crash, record_checkpoint
from app.outbox.publisher import OutboxPublisher
from app.outbox.service import (
    claim_outbox_batch,
    event_envelope,
    mark_published,
    mark_retry,
    record_publish_attempt,
)
from experiments.experiment_006.topology import declare_topology_sync

logger = logging.getLogger(__name__)
_stopping = False


def _install_signal_handlers() -> None:
    def _stop(*_args: object) -> None:
        global _stopping
        _stopping = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)


async def _publish_batch(owner: str, poll_idle_s: float) -> int:
    import asyncio

    settings = Settings()
    publisher = OutboxPublisher(rabbitmq_url=settings.rabbitmq_url)
    await publisher.connect()
    published = 0
    try:
        while not _stopping:
            with SessionLocal() as session:
                rows = claim_outbox_batch(session, owner=owner)
                session.commit()
                claimed = [(row.id, row.attempt_count, event_envelope(row)) for row in rows]

            if not claimed:
                await asyncio.sleep(poll_idle_s)
                continue

            for event_id, attempt_count, envelope in claimed:
                eid = str(event_id)
                maybe_lab_crash("BEFORE_BROKER_PUBLISH", event_id=eid)
                result = await publisher.publish(envelope, event_id=event_id)
                if result.confirmed and result.routed:
                    record_checkpoint(
                        "AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE",
                        event_id=eid,
                        detail={"owner": owner, "attempt": attempt_count},
                        run_id=settings.experiment_006_run_id or None,
                    )
                    maybe_lab_crash(
                        "AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE",
                        event_id=eid,
                    )
                    with SessionLocal() as session:
                        ok = mark_published(session, event_id=event_id, owner=owner)
                        record_publish_attempt(
                            session,
                            event_id=event_id,
                            attempt_number=attempt_count,
                            owner=owner,
                            outcome="confirmed" if ok else "stale_claim",
                            detail=None if ok else "ownership lost before mark",
                        )
                        session.commit()
                    if ok:
                        published += 1
                else:
                    with SessionLocal() as session:
                        mark_retry(
                            session,
                            event_id=event_id,
                            owner=owner,
                            error=result.error or "publish_failed",
                        )
                        record_publish_attempt(
                            session,
                            event_id=event_id,
                            attempt_number=attempt_count,
                            owner=owner,
                            outcome="failed",
                            detail=result.error,
                        )
                        session.commit()
    finally:
        await publisher.close()
    return published


def run_relay_once(*, owner: str | None = None) -> int:
    """Synchronous single-batch relay useful for tests."""
    import asyncio

    settings = Settings()
    declare_topology_sync(settings.rabbitmq_url)
    owner_name = owner or f"relay-{uuid4().hex[:8]}"

    async def _once() -> int:
        publisher = OutboxPublisher(rabbitmq_url=settings.rabbitmq_url)
        await publisher.connect()
        try:
            with SessionLocal() as session:
                rows = claim_outbox_batch(session, owner=owner_name)
                session.commit()
                claimed = [(row.id, row.attempt_count, event_envelope(row)) for row in rows]
            count = 0
            for event_id, attempt_count, envelope in claimed:
                eid = str(event_id)
                maybe_lab_crash("BEFORE_BROKER_PUBLISH", event_id=eid)
                result = await publisher.publish(envelope, event_id=event_id)
                if result.confirmed and result.routed:
                    record_checkpoint(
                        "AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE",
                        event_id=eid,
                        detail={"owner": owner_name},
                    )
                    maybe_lab_crash(
                        "AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE",
                        event_id=eid,
                    )
                    with SessionLocal() as session:
                        ok = mark_published(session, event_id=event_id, owner=owner_name)
                        record_publish_attempt(
                            session,
                            event_id=event_id,
                            attempt_number=attempt_count,
                            owner=owner_name,
                            outcome="confirmed" if ok else "stale_claim",
                        )
                        session.commit()
                    if ok:
                        count += 1
                else:
                    with SessionLocal() as session:
                        mark_retry(
                            session,
                            event_id=event_id,
                            owner=owner_name,
                            error=result.error or "publish_failed",
                        )
                        record_publish_attempt(
                            session,
                            event_id=event_id,
                            attempt_number=attempt_count,
                            owner=owner_name,
                            outcome="failed",
                            detail=result.error,
                        )
                        session.commit()
            return count
        finally:
            await publisher.close()

    return asyncio.run(_once())


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Experiment 006 outbox relay")
    parser.add_argument("--owner", default=None)
    parser.add_argument("--idle-ms", type=float, default=100.0)
    args = parser.parse_args()
    _install_signal_handlers()
    settings = Settings()
    declare_topology_sync(settings.rabbitmq_url)
    owner = args.owner or f"relay-{uuid4().hex[:8]}"
    logger.info("relay_start owner=%s", owner)
    import asyncio

    asyncio.run(_publish_batch(owner, poll_idle_s=args.idle_ms / 1000.0))
    logger.info("relay_stop owner=%s", owner)


if __name__ == "__main__":
    main()
