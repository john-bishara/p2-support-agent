"""Deterministic orchestrator."""

from __future__ import annotations

from typing import Any

AI_LABEL = "KI-generiert / AI-generated"


def render_customer_reply(reply: str, lang: str) -> str:
    raise NotImplementedError


class Pipeline:
    def __init__(self, settings: Any, recordings: str = "inbox") -> None:
        self.settings = settings

    def ingest(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        raise NotImplementedError
