"""Policy guard."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class GuardResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)


def check(reply: str, actions: list[dict[str, Any]], policy: Any, orders: dict[str, Any]) -> GuardResult:
    raise NotImplementedError
