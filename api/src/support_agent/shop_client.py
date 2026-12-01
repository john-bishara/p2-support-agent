"""ShopClient protocol + read-only fixture implementation."""

from __future__ import annotations

from pathlib import Path
from typing import Any


class FixtureShopClient:
    def __init__(self, fixtures_dir: Path) -> None:
        self.fixtures_dir = fixtures_dir

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def get_tracking(self, order_id: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def get_product(self, sku: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def list_policies(self) -> list[dict[str, str]]:
        raise NotImplementedError
