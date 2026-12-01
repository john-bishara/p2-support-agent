"""ShopClient protocol + read-only fixture implementation (stub for Shopify/Shopware/WooCommerce)."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Protocol

ORDER_ID_RE = re.compile(r"^\d{4}$")
SKU_RE = re.compile(r"^BO-[A-Z]{2,6}-\d{3}$")


class ShopClient(Protocol):
    def get_order(self, order_id: str) -> dict[str, Any] | None: ...
    def get_tracking(self, order_id: str) -> dict[str, Any] | None: ...
    def get_product(self, sku: str) -> dict[str, Any] | None: ...
    def list_policies(self) -> list[dict[str, str]]: ...


class FixtureShopClient:
    """Reads fixtures/*.json. Read-only: there are no mutating methods."""

    def __init__(self, fixtures_dir: Path) -> None:
        self.fixtures_dir = fixtures_dir
        orders = json.loads((fixtures_dir / "orders.json").read_text(encoding="utf-8"))
        products = json.loads((fixtures_dir / "products.json").read_text(encoding="utf-8"))
        self._orders: dict[str, dict[str, Any]] = {o["order_id"]: o for o in orders}
        self._products: dict[str, dict[str, Any]] = {p["sku"]: p for p in products}
        self._policies = self._load_policies()

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        if not isinstance(order_id, str) or not ORDER_ID_RE.match(order_id):
            return None
        order = self._orders.get(order_id)
        return copy.deepcopy(order) if order else None

    def get_tracking(self, order_id: str) -> dict[str, Any] | None:
        order = self.get_order(order_id)
        if order is None:
            return None
        keys = ("order_id", "status", "carrier", "tracking_id", "shipped_at", "estimated_delivery", "delivered_at")
        return {k: order[k] for k in keys}

    def get_product(self, sku: str) -> dict[str, Any] | None:
        if not isinstance(sku, str) or not SKU_RE.match(sku):
            return None
        product = self._products.get(sku)
        return copy.deepcopy(product) if product else None

    def list_policies(self) -> list[dict[str, str]]:
        return [dict(p) for p in self._policies]

    def _load_policies(self) -> list[dict[str, str]]:
        """Split each policy markdown file into '## ' sections (one search chunk per section)."""
        chunks: list[dict[str, str]] = []
        base = self.fixtures_dir / "policies"
        for lang_dir in sorted(p for p in base.iterdir() if p.is_dir()):
            for md in sorted(lang_dir.glob("*.md")):
                doc = f"{lang_dir.name}/{md.name}"
                for i, section in enumerate(re.split(r"\n(?=## )", md.read_text(encoding="utf-8"))):
                    if not section.startswith("## "):
                        continue
                    title, _, body = section.partition("\n")
                    chunks.append({"id": f"{doc}#{i}", "doc": doc, "lang": lang_dir.name,
                                   "section": title.removeprefix("## ").strip(), "text": section.strip()})
                    del body
        return chunks
