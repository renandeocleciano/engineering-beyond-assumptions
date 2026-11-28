"""Account setup for Experiment 004 HTTP workloads (outside measurement window)."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

import httpx


@dataclass(frozen=True)
class AccountPair:
    source_id: str
    destination_id: str


@dataclass(frozen=True)
class WorkloadPlan:
    name: str
    pairs: list[AccountPair]
    amount_minor: int
    currency: str = "USD"


async def _create_account(client: httpx.AsyncClient, currency: str = "USD") -> str:
    response = await client.post("/accounts", json={"currency": currency})
    response.raise_for_status()
    return str(response.json()["id"])


async def _fund(client: httpx.AsyncClient, account_id: str, amount: int) -> None:
    response = await client.post(f"/accounts/{account_id}/fund", json={"amount_minor": amount})
    response.raise_for_status()


async def setup_independent(
    client: httpx.AsyncClient,
    *,
    pairs: int,
    amount_minor: int,
    funding_per_source: int,
) -> WorkloadPlan:
    built: list[AccountPair] = []
    for _ in range(pairs):
        source = await _create_account(client)
        destination = await _create_account(client)
        await _fund(client, source, funding_per_source)
        built.append(AccountPair(source, destination))
    return WorkloadPlan(name="independent", pairs=built, amount_minor=amount_minor)


async def setup_shared_source(
    client: httpx.AsyncClient,
    *,
    destinations: int,
    amount_minor: int,
    funding: int,
) -> WorkloadPlan:
    source = await _create_account(client)
    await _fund(client, source, funding)
    built = [
        AccountPair(source, await _create_account(client)) for _ in range(destinations)
    ]
    return WorkloadPlan(name="shared_source", pairs=built, amount_minor=amount_minor)


async def setup_mixed(
    client: httpx.AsyncClient,
    *,
    independent_pairs: int,
    hot_destinations: int,
    amount_minor: int,
    independent_funding: int,
    hot_funding: int,
) -> WorkloadPlan:
    independent = await setup_independent(
        client,
        pairs=independent_pairs,
        amount_minor=amount_minor,
        funding_per_source=independent_funding,
    )
    hot = await setup_shared_source(
        client,
        destinations=hot_destinations,
        amount_minor=amount_minor,
        funding=hot_funding,
    )
    return WorkloadPlan(
        name="mixed",
        pairs=[*independent.pairs, *hot.pairs],
        amount_minor=amount_minor,
    )


def unique_idempotency_key(prefix: str = "e4") -> str:
    return f"{prefix}-{uuid4()}"
