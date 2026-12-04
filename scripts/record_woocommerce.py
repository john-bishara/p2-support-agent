"""Record the local WooCommerce store's REST answers for the offline contract tests (CI has no Docker).

    uv run --project api python scripts/seed_woocommerce.py      # first: start + seed the store
    uv run --project api python scripts/record_woocommerce.py

Asks the real store, through the real WooCommerceShopClient, for every fixture order and product plus every order
number and SKU mentioned in the fixture messages (so misses are recorded too), and writes the raw JSON answers to
fixtures/woocommerce/responses.json, keyed by the request without its auth parameters. No key or signature is
stored: the keys come from data/woocommerce_local.json (gitignored) and are dropped from the request key.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api" / "src"))

from support_agent.woocommerce import WooCommerceShopClient, request_key  # noqa: E402

FIXTURES = ROOT / "fixtures"
OUT = FIXTURES / "woocommerce" / "responses.json"
KEYS_FILE = ROOT / "data" / "woocommerce_local.json"
MESSAGE_DIRS = ("inbox", "heldout", "whatsapp", "adversarial", "intercom")
# Misses the contract tests ask for explicitly (tests/test_shop_contract.py).
EXTRA_ORDERS = {"1000", "1061", "9999"}
EXTRA_SKUS = {"BO-TENT-999"}


def mentioned_ids() -> tuple[set[str], set[str]]:
    """Every 4-digit number and SKU in the fixture messages: a superset of what the pipeline will look up."""
    orders: set[str] = set()
    skus: set[str] = set()
    for d in MESSAGE_DIRS:
        for path in (FIXTURES / d).rglob("*.json"):
            text = path.read_text(encoding="utf-8")
            orders |= set(re.findall(r"(?<!\d)\d{4}(?!\d)", text))
            skus |= set(re.findall(r"\bBO-[A-Z]{2,6}-\d{3}\b", text))
    return orders, skus


def main() -> None:
    keys = json.loads(KEYS_FILE.read_text(encoding="utf-8"))
    recorded: dict[str, dict[str, Any]] = {}
    real = httpx.HTTPTransport()

    class Recorder(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            response = real.handle_request(request)
            response.read()
            recorded[request_key(request)] = {"status": response.status_code, "body": response.json()}
            return response

    client = WooCommerceShopClient(keys["base_url"], keys["consumer_key"], keys["consumer_secret"], FIXTURES,
                                   transport=Recorder())
    orders = [o["order_id"] for o in json.loads((FIXTURES / "orders.json").read_text(encoding="utf-8"))]
    products = [p["sku"] for p in json.loads((FIXTURES / "products.json").read_text(encoding="utf-8"))]
    extra_orders, extra_skus = mentioned_ids()
    extra_orders |= EXTRA_ORDERS
    extra_skus |= EXTRA_SKUS
    for oid in sorted(set(orders) | extra_orders):
        client.get_order(oid)
    for sku in sorted(set(products) | extra_skus):
        client.get_product(sku)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({
        "source": "local WooCommerce in Docker (compose.woo.yaml) seeded by scripts/seed_woocommerce.py",
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "responses": dict(sorted(recorded.items())),
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(recorded)} responses -> {OUT.relative_to(ROOT).as_posix()}")


if __name__ == "__main__":
    main()
