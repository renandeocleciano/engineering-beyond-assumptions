"""Multi-process concurrent promotion CAS experiment."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from experiments.experiment_009.concurrent_promotion import run_concurrent_promotion

pytestmark = pytest.mark.postgres


def test_concurrent_promotion_single_winner(tmp_path: Path) -> None:
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("set DATABASE_URL to a migrated PostgreSQL database")
    out = run_concurrent_promotion(out_dir=tmp_path / "concurrent")
    assert out["verified"]["single_winner"] is True
    assert out["verified"]["loser_conflict"] is True
    assert out["verified"]["idempotent"] is True
    assert out["verified"]["loser_cannot_overwrite"] is True
    assert out["winners_count"] == 1
