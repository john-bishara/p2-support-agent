"""MCP server shop-readonly."""

from __future__ import annotations

from typing import Any

READ_ONLY_TOOL_NAMES = ("get_order", "get_tracking", "get_product", "search_policy")


class ReadOnlyTools:
    def __init__(self, shop: Any) -> None:
        self.shop = shop


def build_server(shop: Any) -> Any:
    raise NotImplementedError
