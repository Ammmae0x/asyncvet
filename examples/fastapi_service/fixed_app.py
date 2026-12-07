"""Fixed async endpoint offloading legacy sync billing via `asyncio.to_thread`."""

from __future__ import annotations

import asyncio

from legacy_billing import submit_payment


async def create_order(order_id: str, amount_cents: int) -> dict[str, str]:
    status = await asyncio.to_thread(submit_payment, order_id, amount_cents)
    return {"order_id": order_id, "gateway_status": status}
