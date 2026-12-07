"""Legacy synchronous billing helper that uses blocking `requests.post`."""

from __future__ import annotations

import requests


def _send_gateway_request(payload: dict[str, int | str]) -> str:
    resp = requests.post("https://billing.example.invalid/charge", json=payload, timeout=5)
    return str(resp.status_code)


def submit_payment(order_id: str, amount_cents: int) -> str:
    payload: dict[str, int | str] = {"order_id": order_id, "amount_cents": amount_cents}
    return _send_gateway_request(payload)
