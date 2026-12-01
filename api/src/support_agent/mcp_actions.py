"""MCP server shop-actions (token-gated)."""

from __future__ import annotations

from typing import Any


class ActionTools:
    def __init__(self, store: Any) -> None:
        self.store = store

    def create_refund_request(self, order_id: str, amount_eur: float, approval_token: str) -> dict[str, Any]:
        raise NotImplementedError

    def create_return_label_request(self, order_id: str, approval_token: str) -> dict[str, Any]:
        raise NotImplementedError


def build_server(tools: ActionTools) -> Any:
    raise NotImplementedError
