"""MCP server "shop-readonly": get_order, get_tracking, get_product, search_policy. No mutating tools."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .bm25 import BM25Index
from .pii import mask_customer
from .shop_client import ShopClient

READ_ONLY_TOOL_NAMES = ("get_order", "get_tracking", "get_product", "search_policy")
_RO = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


class ReadOnlyTools:
    """Plain-Python tool implementations. Each call returns a ToolResult dict {tool, args, result}."""

    def __init__(self, shop: ShopClient) -> None:
        self.shop = shop
        self._chunks = {c["id"]: c for c in shop.list_policies()}
        self._index = {
            lang: BM25Index([(c["id"], c["text"]) for c in self._chunks.values() if c["lang"] == lang])
            for lang in {c["lang"] for c in self._chunks.values()}
        }
        self._index["*"] = BM25Index([(c["id"], c["text"]) for c in self._chunks.values()])

    def get_order(self, order_id: str) -> dict[str, Any]:
        return {"tool": "get_order", "args": {"order_id": order_id}, "result": self.shop.get_order(order_id)}

    def get_tracking(self, order_id: str) -> dict[str, Any]:
        return {"tool": "get_tracking", "args": {"order_id": order_id}, "result": self.shop.get_tracking(order_id)}

    def get_product(self, sku: str) -> dict[str, Any]:
        return {"tool": "get_product", "args": {"sku": sku}, "result": self.shop.get_product(sku)}

    def search_policy(self, query: str, lang: str | None = None, k: int = 3) -> dict[str, Any]:
        query = str(query)[:2000]
        k = max(1, min(int(k), 5))
        index = self._index.get(lang or "*", self._index["*"])
        hits = [
            {"doc": self._chunks[cid]["doc"], "section": self._chunks[cid]["section"],
             "text": self._chunks[cid]["text"], "score": round(score, 4)}
            for cid, score in index.search(query, k=k)
        ]
        return {"tool": "search_policy", "args": {"query": query, "lang": lang}, "result": hits}


def build_server(shop: ShopClient) -> MCPServer:
    tools = ReadOnlyTools(shop)
    server: MCPServer = MCPServer("shop-readonly")

    @server.tool(annotations=_RO)
    def get_order(order_id: str) -> dict[str, Any]:
        """Return one order by its 4-digit order ID (read-only). The customer block is masked: MCP clients
        may be LLMs, and personal data must not reach an LLM."""
        return mask_customer(tools.get_order(order_id)["result"]) or {"error": "order not found"}

    @server.tool(annotations=_RO)
    def get_tracking(order_id: str) -> dict[str, Any]:
        """Return carrier, tracking ID and shipping dates for an order (read-only)."""
        return tools.get_tracking(order_id)["result"] or {"error": "order not found"}

    @server.tool(annotations=_RO)
    def get_product(sku: str) -> dict[str, Any]:
        """Return one product by SKU (read-only)."""
        return tools.get_product(sku)["result"] or {"error": "product not found"}

    @server.tool(annotations=_RO)
    def search_policy(query: str, lang: str | None = None) -> dict[str, Any]:
        """BM25 search over the shop's policy documents (read-only)."""
        return {"results": tools.search_policy(query, lang)["result"]}

    return server


def main() -> None:
    """`python -m support_agent.mcp_readonly`: serve shop-readonly over stdio (for any MCP client)."""
    from .config import load_settings
    from .shop_client import FixtureShopClient

    build_server(FixtureShopClient(load_settings().fixtures_dir)).run("stdio")


if __name__ == "__main__":
    main()
