"""Escalation keywords."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EscalationResult:
    escalate: bool
    reason: str | None = None
    matched: str | None = None


def check(text: str) -> EscalationResult:
    raise NotImplementedError
