"""Corrected retry counter semantics for Experiment 004."""

from __future__ import annotations

import asyncio

from experiments.experiment_004.generator import GeneratorConfig, run_open_loop
from experiments.experiment_004.workloads import AccountPair, WorkloadPlan


class _FakeResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}


class _TimeoutClient:
    def __init__(self, *, succeed_on: int | None = None) -> None:
        self.calls = 0
        self.succeed_on = succeed_on

    async def post(self, path: str, **kwargs: object) -> _FakeResponse:
        del path, kwargs
        import httpx

        self.calls += 1
        if self.succeed_on is not None and self.calls >= self.succeed_on:
            return _FakeResponse(201)
        raise httpx.ReadTimeout("simulated")


class _RejectClient:
    async def post(self, path: str, **kwargs: object) -> _FakeResponse:
        del path, kwargs
        return _FakeResponse(503)


class _OkClient:
    async def post(self, path: str, **kwargs: object) -> _FakeResponse:
        del path, kwargs
        await asyncio.sleep(0.001)
        return _FakeResponse(201)


def _plan() -> WorkloadPlan:
    return WorkloadPlan(
        name="independent",
        pairs=[AccountPair("s", "d")],
        amount_minor=1,
    )


def test_none_policy_terminal_failure_is_not_retry_budget_exhausted() -> None:
    async def _run() -> None:
        acc, _ = await run_open_loop(
            _TimeoutClient(),  # type: ignore[arg-type]
            _plan(),
            GeneratorConfig(
                base_url="http://test",
                offered_rps=20.0,
                duration_s=0.1,
                warmup_s=0.0,
                recovery_s=0.0,
                attempt_timeout_s=0.05,
                retry_policy="none",
                seed=1,
                run_id="nonefail",
            ),
        )
        assert acc.logical_scheduled == 2
        assert acc.retry_budget_exhausted == 0
        assert acc.terminal_failure_without_retry == acc.logical_unknown + acc.logical_failed
        assert acc.retry_attempts == 0

    asyncio.run(_run())


def test_immediate_retry_counts_budget_exhausted() -> None:
    async def _run() -> None:
        acc, _ = await run_open_loop(
            _TimeoutClient(),  # type: ignore[arg-type]
            _plan(),
            GeneratorConfig(
                base_url="http://test",
                offered_rps=10.0,
                duration_s=0.1,
                warmup_s=0.0,
                recovery_s=0.0,
                attempt_timeout_s=0.02,
                retry_policy="immediate",
                seed=1,
                run_id="immedfail",
                max_concurrent_attempts=50,
            ),
        )
        assert acc.attempts > acc.logical_scheduled
        assert acc.retry_attempts > 0
        assert acc.logical_with_retry > 0
        assert acc.retry_budget_exhausted > 0
        assert acc.terminal_failure_without_retry == 0

    asyncio.run(_run())


def test_none_success_does_not_mark_exhausted() -> None:
    async def _run() -> None:
        acc, _ = await run_open_loop(
            _OkClient(),  # type: ignore[arg-type]
            _plan(),
            GeneratorConfig(
                base_url="http://test",
                offered_rps=40.0,
                duration_s=0.1,
                warmup_s=0.0,
                recovery_s=0.0,
                retry_policy="none",
                seed=2,
                run_id="nonesuccess",
            ),
        )
        assert acc.logical_completed == acc.logical_scheduled
        assert acc.retry_budget_exhausted == 0
        assert acc.terminal_failure_without_retry == 0
        assert acc.logical_summary()["retry_exhausted"] == 0  # corrected alias

    asyncio.run(_run())


def test_503_with_none_is_terminal_without_retry() -> None:
    async def _run() -> None:
        acc, _ = await run_open_loop(
            _RejectClient(),  # type: ignore[arg-type]
            _plan(),
            GeneratorConfig(
                base_url="http://test",
                offered_rps=20.0,
                duration_s=0.1,
                warmup_s=0.0,
                recovery_s=0.0,
                retry_policy="none",
                seed=3,
                run_id="reject",
            ),
        )
        assert acc.overload_503 == acc.attempts
        assert acc.retry_budget_exhausted == 0
        assert acc.terminal_failure_without_retry == acc.logical_failed
        assert acc.logical_failed == acc.logical_scheduled

    asyncio.run(_run())
