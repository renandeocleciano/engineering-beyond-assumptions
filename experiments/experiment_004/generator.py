"""Open-loop asynchronous HTTP load generator for Experiment 004.

Arrivals are scheduled independently of response completion. Schedule lag is
recorded when the event loop cannot dispatch on time. Concurrent HTTP attempts
and pending logical work are bounded; pressure is recorded rather than silently
converting the workload into closed-loop traffic.
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from typing import Any

import httpx

from experiments.experiment_004.metrics import RunAccumulators
from experiments.experiment_004.retries import (
    POLICIES,
    backoff_delay_ms,
    classify_attempt,
    is_retryable,
)
from experiments.experiment_004.workloads import WorkloadPlan, unique_idempotency_key


@dataclass
class GeneratorConfig:
    base_url: str
    offered_rps: float
    duration_s: float
    warmup_s: float = 0.0
    recovery_s: float = 0.0
    attempt_timeout_s: float = 1.0
    retry_policy: str = "none"
    seed: int = 42
    run_id: str = "run"
    max_in_flight_logical: int = 2_000
    max_concurrent_attempts: int = 500
    max_pending_scheduled: int = 2_000
    max_awaiting_retry: int = 2_000
    http_max_connections: int = 100
    http_max_keepalive: int = 50


def build_http_client(config: GeneratorConfig, *, timeout: float = 60.0) -> httpx.AsyncClient:
    limits = httpx.Limits(
        max_connections=config.http_max_connections,
        max_keepalive_connections=config.http_max_keepalive,
    )
    return httpx.AsyncClient(base_url=config.base_url, timeout=timeout, limits=limits)


async def run_open_loop(
    client: httpx.AsyncClient,
    plan: WorkloadPlan,
    config: GeneratorConfig,
) -> tuple[RunAccumulators, dict[str, Any]]:
    policy = POLICIES[config.retry_policy]
    rng = random.Random(config.seed)
    acc = RunAccumulators()
    pair_count = len(plan.pairs)
    if pair_count < 1:
        raise ValueError("workload plan has no account pairs")

    total_s = config.warmup_s + config.duration_s
    interval = 1.0 / config.offered_rps if config.offered_rps > 0 else total_s
    scheduled = int(config.offered_rps * config.duration_s)
    warmup_n = int(config.offered_rps * config.warmup_s)
    total_logical = warmup_n + scheduled

    t0 = time.perf_counter()
    logical_sem = asyncio.Semaphore(config.max_in_flight_logical)
    attempt_sem = asyncio.Semaphore(config.max_concurrent_attempts)
    tasks: list[asyncio.Task[None]] = []
    in_flight_attempts = 0
    pending_scheduled = 0
    awaiting_retry = 0
    in_flight_lock = asyncio.Lock()
    pending_lock = asyncio.Lock()
    retry_lock = asyncio.Lock()

    async def one_logical(index: int, measure: bool, scheduled_at: float) -> None:
        nonlocal in_flight_attempts, awaiting_retry
        pair = plan.pairs[index % pair_count]
        op_id = f"{config.run_id}-op-{index:06d}"
        # Measured keys use "-m-" so per-cell DB accounting can exclude warmup.
        key_prefix = (
            f"e4-{config.run_id}-m-{index:06d}"
            if measure
            else f"e4-{config.run_id}-w-{index:06d}"
        )
        key = unique_idempotency_key(key_prefix)
        if measure:
            acc.logical_scheduled += 1
            acc.operation_ids.append(op_id)
            acc.idempotency_keys.append(key)

        deadline = (
            None
            if policy.logical_deadline_ms is None
            else time.perf_counter() + policy.logical_deadline_ms / 1000.0
        )
        logical_start = time.perf_counter()
        outcome = "failed"
        saw_retry = False
        async with logical_sem:
            if measure:
                acc.logical_dispatched += 1
            for attempt in range(policy.max_attempts):
                if deadline is not None and time.perf_counter() >= deadline:
                    if measure:
                        acc.logical_deadline_exhausted += 1
                        if attempt > 0:
                            acc.retry_budget_exhausted += 1
                        else:
                            acc.terminal_failure_without_retry += 1
                    outcome = "unknown"
                    break

                dispatch_ready = time.perf_counter()
                lag = dispatch_ready - (t0 + scheduled_at)
                if measure:
                    acc.schedule_lag_s.append(max(0.0, lag))
                    acc.generator_queue_delay_s.append(max(0.0, lag))
                    if lag > interval:
                        acc.missed_arrivals += 1

                acquired_retry = False
                if attempt > 0:
                    async with retry_lock:
                        if awaiting_retry >= config.max_awaiting_retry:
                            if measure:
                                acc.pending_limit_drops += 1
                                acc.logical_dropped_pending += 1
                            outcome = "unknown"
                            break
                        awaiting_retry += 1
                        acquired_retry = True

                wait_for_attempt = time.perf_counter()
                async with attempt_sem:
                    if measure and time.perf_counter() - wait_for_attempt > 0.0005:
                        acc.attempt_limit_waits += 1
                    async with in_flight_lock:
                        in_flight_attempts += 1
                        acc.max_in_flight_attempts_seen = max(
                            acc.max_in_flight_attempts_seen, in_flight_attempts
                        )
                    queue_wait = time.perf_counter() - wait_for_attempt
                    http_start = time.perf_counter()
                    status: int | None = None
                    timed_out = False
                    error: str | None = None
                    retry_after: float | None = None
                    try:
                        response = await client.post(
                            "/transfers",
                            headers={"Idempotency-Key": key},
                            json={
                                "source_account_id": pair.source_id,
                                "destination_account_id": pair.destination_id,
                                "amount_minor": plan.amount_minor,
                                "currency": plan.currency,
                            },
                            timeout=config.attempt_timeout_s,
                        )
                        status = response.status_code
                        if "Retry-After" in response.headers:
                            try:
                                retry_after = float(response.headers["Retry-After"])
                            except ValueError:
                                retry_after = None
                    except httpx.TimeoutException:
                        timed_out = True
                        error = "timeout"
                    except httpx.HTTPError as exc:
                        error = type(exc).__name__
                    http_end = time.perf_counter()
                    async with in_flight_lock:
                        in_flight_attempts = max(0, in_flight_attempts - 1)

                if acquired_retry:
                    async with retry_lock:
                        awaiting_retry = max(0, awaiting_retry - 1)

                http_wall = http_end - http_start
                kind = classify_attempt(status_code=status, timed_out=timed_out, error=error)
                if measure:
                    acc.attempts += 1
                    if attempt > 0:
                        acc.retry_attempts += 1
                        saw_retry = True
                    acc.attempt_latencies_s.append(http_wall + queue_wait)
                    acc.http_wall_latencies_s.append(http_wall)
                    acc.client_queue_wait_s.append(queue_wait)
                    if timed_out:
                        acc.timeouts += 1
                        overshoot = http_wall - config.attempt_timeout_s
                        if overshoot > 0:
                            acc.timeout_overshoot_s.append(overshoot)
                    acc.failure_classes[kind.value] += 1
                    if status is not None:
                        acc.status_counts[str(status)] += 1
                        if status == 429:
                            acc.overload_429 += 1
                        if status == 503:
                            acc.overload_503 += 1
                        if 200 <= status < 300:
                            acc.success_attempt_latencies_s.append(http_wall)

                if kind.value == "success":
                    outcome = "completed"
                    break
                if not is_retryable(kind):
                    outcome = "failed"
                    if measure and attempt == 0:
                        acc.terminal_failure_without_retry += 1
                    break
                if attempt + 1 >= policy.max_attempts:
                    if measure:
                        if attempt == 0:
                            acc.terminal_failure_without_retry += 1
                        else:
                            acc.retry_budget_exhausted += 1
                    outcome = "unknown" if timed_out else "failed"
                    break
                delay_ms = backoff_delay_ms(
                    policy,
                    attempt_index=attempt,
                    rng=rng,
                    retry_after_s=retry_after,
                )
                if deadline is not None:
                    remaining_ms = (deadline - time.perf_counter()) * 1000.0
                    if remaining_ms <= 0:
                        if measure:
                            acc.logical_deadline_exhausted += 1
                            if attempt > 0:
                                acc.retry_budget_exhausted += 1
                        outcome = "unknown" if timed_out else "failed"
                        break
                    delay_ms = min(delay_ms, remaining_ms)
                if delay_ms > 0:
                    sleep_s = delay_ms / 1000.0
                    if measure:
                        acc.retry_backoff_s.append(sleep_s)
                    await asyncio.sleep(sleep_s)

        logical_end = time.perf_counter()
        if measure:
            if saw_retry:
                acc.logical_with_retry += 1
            acc.logical_latencies_s.append(logical_end - logical_start)
            if outcome == "completed":
                acc.logical_completed += 1
                acc.success_logical_latencies_s.append(logical_end - logical_start)
                acc.completed_operation_ids.append(op_id)
            elif outcome == "unknown":
                acc.logical_unknown += 1
                acc.unknown_operation_ids.append(op_id)
            else:
                acc.logical_failed += 1
                acc.failed_operation_ids.append(op_id)

    for index in range(total_logical):
        measure = index >= warmup_n
        scheduled_at = index * interval
        delay = (t0 + scheduled_at) - time.perf_counter()
        if delay > 0:
            await asyncio.sleep(delay)
        async with pending_lock:
            if pending_scheduled >= config.max_pending_scheduled:
                if measure:
                    acc.pending_limit_drops += 1
                    acc.logical_scheduled += 1
                    acc.logical_dropped_pending += 1
                    acc.logical_unknown += 1
                continue
            pending_scheduled += 1

        async def _wrapped(
            i: int = index, m: bool = measure, s_at: float = scheduled_at
        ) -> None:
            nonlocal pending_scheduled
            try:
                await one_logical(i, m, s_at)
            finally:
                async with pending_lock:
                    pending_scheduled = max(0, pending_scheduled - 1)

        tasks.append(asyncio.create_task(_wrapped()))

    if tasks:
        await asyncio.gather(*tasks)

    if config.recovery_s > 0:
        await asyncio.sleep(config.recovery_s)

    meta = {
        "warmup_logical": warmup_n,
        "measured_logical_scheduled": scheduled,
        "interval_s": interval,
        "retry_policy": policy.name,
        "seed": config.seed,
        "run_id": config.run_id,
        "attempt_timeout_s": config.attempt_timeout_s,
        "logical_deadline_ms": policy.logical_deadline_ms,
        "latency_from": (
            "http_wall=request_start_to_response; "
            "attempt=http_wall+attempt_sem_wait; "
            "logical=start_to_terminal"
        ),
        "arrival_model": "open_loop",
        "limits": {
            "max_in_flight_logical": config.max_in_flight_logical,
            "max_concurrent_attempts": config.max_concurrent_attempts,
            "max_pending_scheduled": config.max_pending_scheduled,
            "max_awaiting_retry": config.max_awaiting_retry,
            "http_max_connections": config.http_max_connections,
            "http_max_keepalive": config.http_max_keepalive,
        },
    }
    return acc, meta


async def fetch_lab_metrics(client: httpx.AsyncClient) -> dict[str, Any] | None:
    try:
        response = await client.get("/lab/experiment-004/metrics", timeout=2.0)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        payload = response.json()
        assert isinstance(payload, dict)
        return payload
    except httpx.HTTPError:
        return None
