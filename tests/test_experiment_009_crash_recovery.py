"""Hard os._exit crash recovery for selected release boundaries."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from experiments.experiment_009.crash_recovery import run_crash_suite

pytestmark = pytest.mark.postgres


def test_hard_process_crash_recovery_suite(tmp_path: Path) -> None:
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("set DATABASE_URL to a migrated PostgreSQL database")
    summary = run_crash_suite(out_dir=tmp_path / "crash")
    assert summary["all_hard_exits"] is True
    for cell in summary["scenarios"]:
        assert cell["exit_code"] == 33
        assert cell["hard_os_exit"] is True
        assert cell["verified"]["durable_state_readable"] is True
        assert cell["verified"]["evidence_durable"] is True
        assert cell["verified"]["approval_durable"] is True
        assert cell["verified"]["rollback_recovered"] is True
        assert cell["verified"]["not_promoted_before_cas"] is True
