"""Canonical fingerprints and merchant references for payments."""

from __future__ import annotations

import hashlib
import json
from uuid import uuid4

from app.ledger.fingerprint import validate_idempotency_key

PAYMENT_SCOPE = "lab.payment"


def payment_fingerprint(*, amount_minor: int, currency: str) -> str:
    """Fingerprint the client-visible payment payload (not the merchant reference).

    Merchant reference is generated once per logical payment and must remain
    stable across retries; it is therefore excluded from the conflict digest.
    """
    payload = {
        "amount_minor": amount_minor,
        "currency": currency.upper(),
        "operation": "payment",
        "scope": PAYMENT_SCOPE,
    }
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def new_merchant_reference(prefix: str = "pay") -> str:
    return f"{prefix}-{uuid4()}"


__all__ = [
    "PAYMENT_SCOPE",
    "payment_fingerprint",
    "new_merchant_reference",
    "validate_idempotency_key",
]
