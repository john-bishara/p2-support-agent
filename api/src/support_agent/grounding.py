"""Grounding checker (fail closed)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Facts:
    amounts: set[Any] = field(default_factory=set)
    dates: set[Any] = field(default_factory=set)
    order_ids: set[str] = field(default_factory=set)
    tracking_ids: set[str] = field(default_factory=set)
    relative_dates: set[str] = field(default_factory=set)


@dataclass
class GroundingResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    draft: dict[str, Any] | None = None


def extract_facts(text: str) -> Facts:
    raise NotImplementedError


def parse_draft(raw: str) -> dict[str, Any] | None:
    raise NotImplementedError


def check(raw: str, tool_results: list[dict[str, Any]]) -> GroundingResult:
    raise NotImplementedError
