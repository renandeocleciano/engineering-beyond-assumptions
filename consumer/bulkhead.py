"""Simple in-process bulkhead slots for fresh / retry / replay / probe traffic."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from consumer.settings import ConsumerSettings


@dataclass
class Bulkheads:
    fresh: threading.BoundedSemaphore = field(init=False)
    retry: threading.BoundedSemaphore = field(init=False)
    replay: threading.BoundedSemaphore = field(init=False)
    probe: threading.BoundedSemaphore = field(init=False)

    def __post_init__(self) -> None:
        settings = ConsumerSettings()
        self.fresh = threading.BoundedSemaphore(settings.bulkhead_fresh)
        self.retry = threading.BoundedSemaphore(settings.bulkhead_retry)
        self.replay = threading.BoundedSemaphore(settings.bulkhead_replay)
        self.probe = threading.BoundedSemaphore(settings.bulkhead_probe)

    def try_acquire(self, klass: str) -> bool:
        sem = {
            "fresh": self.fresh,
            "retry": self.retry,
            "replay": self.replay,
            "probe": self.probe,
        }.get(klass)
        if sem is None:
            return False
        return sem.acquire(blocking=False)

    def release(self, klass: str) -> None:
        sem = {
            "fresh": self.fresh,
            "retry": self.retry,
            "replay": self.replay,
            "probe": self.probe,
        }.get(klass)
        if sem is not None:
            sem.release()


bulkheads = Bulkheads()


def reset_bulkheads() -> None:
    """Recreate bulkhead semaphores from current settings (test isolation)."""
    global bulkheads
    bulkheads = Bulkheads()
