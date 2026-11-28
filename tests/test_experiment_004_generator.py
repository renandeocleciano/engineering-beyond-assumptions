"""Generator scheduling helpers for Experiment 004."""

from __future__ import annotations

import asyncio

from experiments.experiment_004.generator import GeneratorConfig, run_open_loop
from experiments.experiment_004.workloads import AccountPair, WorkloadPlan


class _FakeResponse:
    def __init__(self, status_code: int = 201) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}


class _FakeClient:
    def __init__(self) -> None:
        self.calls = 0

    async def post(self, path: str, **kwargs: object) -> _FakeResponse:
        del path, kwargs
        self.calls += 1
        await asyncio.sleep(0.001)
        return _FakeResponse(201)


def test_open_loop_schedules_measured_operations() -> None:
    client = _FakeClient()
    plan = WorkloadPlan(
        name="independent",
        pairs=[AccountPair("s", "d")],
        amount_minor=1,
    )

    async def _run() -> None:
        acc, meta = await run_open_loop(
            client,  # type: ignore[arg-type]
            plan,
            GeneratorConfig(
                base_url="http://test",
                offered_rps=50.0,
                duration_s=0.2,
                warmup_s=0.0,
                recovery_s=0.0,
                attempt_timeout_s=1.0,
                retry_policy="none",
                seed=1,
                run_id="gensched",
                max_concurrent_attempts=100,
                http_max_connections=20,
            ),
        )
        assert acc.logical_scheduled == 10
        assert acc.logical_dispatched == 10
        assert acc.logical_completed == 10
        assert client.calls == 10
        assert meta["arrival_model"] == "open_loop"
        assert meta["limits"]["http_max_connections"] == 20
        assert len(acc.schedule_lag_s) == 10
        assert acc.retry_budget_exhausted == 0

    asyncio.run(_run())
