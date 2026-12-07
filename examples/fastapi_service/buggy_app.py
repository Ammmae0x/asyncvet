"""Buggy async endpoint calling synchronous `submit_payment` directly."""

from __future__ import annotations

from legacy_billing import submit_payment


async def create_order(order_id: str, amount_cents: int) -> dict[str, str]:
    status = submit_payment(order_id, amount_cents)
    return {"order_id": order_id, "gateway_status": status}
