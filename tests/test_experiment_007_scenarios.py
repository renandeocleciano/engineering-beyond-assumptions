"""Integration smoke for Experiment 007 strategy cells."""

from __future__ import annotations

import pytest

from experiments.experiment_007.scenarios import run_scenario

pytestmark = [pytest.mark.postgres]


@pytest.mark.parametrize("name", ["A", "B", "C", "E", "F"])
def test_scenario_smoke(name: str) -> None:
    result = run_scenario(name, repetition=1)
    assert "logical_operations_offered" in result.evidence
    assert result.evidence["duplicate_business_effects"] == 0
    # Amplification / completion fields must be measured (not placeholder nulls for offered).
    assert result.evidence["logical_operations_offered"] > 0
