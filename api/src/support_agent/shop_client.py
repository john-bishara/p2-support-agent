"""ShopClient protocol, the read-only fixture implementation, and the backend choice.

Backends (SUPPORT_AGENT_SHOP_BACKEND): `fixtures` (default, fixtures/*.json) or `woocommerce` (woocommerce.py, the
WooCommerce REST API). Both return the same dicts for the same shop data."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from .config import Settings

ORDER_ID_RE = re.compile(r"^\d{4}$")
SKU_RE = re.compile(r"^BO-[A-Z]{2,6}-\d{3}$")
TRACKING_KEYS = ("order_id", "status", "carrier", "tracking_id", "shipped_at", "estimated_delivery", "delivered_at")
SHOP_BACKENDS = ("fixtures", "woocommerce")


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
        self._policies = load_policies(fixtures_dir)

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        if not isinstance(order_id, str) or not ORDER_ID_RE.match(order_id):
            return None
        order = self._orders.get(order_id)
        return copy.deepcopy(order) if order else None

    def get_tracking(self, order_id: str) -> dict[str, Any] | None:
        order = self.get_order(order_id)
        if order is None:
            return None
        return {k: order[k] for k in TRACKING_KEYS}

    def get_product(self, sku: str) -> dict[str, Any] | None:
        if not isinstance(sku, str) or not SKU_RE.match(sku):
            return None
        product = self._products.get(sku)
        return copy.deepcopy(product) if product else None

    def list_policies(self) -> list[dict[str, str]]:
        return [dict(p) for p in self._policies]


def load_policies(fixtures_dir: Path) -> list[dict[str, str]]:
    """Split each policy markdown file into '## ' sections (one search chunk per section). Shared by every backend:
    shop systems such as WooCommerce have no structured policy data."""
    chunks: list[dict[str, str]] = []
    base = fixtures_dir / "policies"
    for lang_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        for md in sorted(lang_dir.glob("*.md")):
            doc = f"{lang_dir.name}/{md.name}"
            for i, section in enumerate(re.split(r"\n(?=## )", md.read_text(encoding="utf-8"))):
                if not section.startswith("## "):
                    continue
                title = section.partition("\n")[0]
                chunks.append({"id": f"{doc}#{i}", "doc": doc, "lang": lang_dir.name,
                               "section": title.removeprefix("## ").strip(), "text": section.strip()})
    return chunks


def build_shop_client(settings: Settings) -> ShopClient:
    """The configured backend. `woocommerce` needs the base URL and a read-only REST key (consumer key + secret)."""
    if settings.shop_backend == "woocommerce":
        from .woocommerce import WooCommerceShopClient

        return WooCommerceShopClient(settings.woo_base_url, settings.woo_consumer_key, settings.woo_consumer_secret,
                                     settings.fixtures_dir, timeout_s=settings.woo_timeout_s,
                                     allow_insecure_http=settings.woo_allow_insecure_http)
    return FixtureShopClient(settings.fixtures_dir)
