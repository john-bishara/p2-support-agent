"""LLM clients (recorded offline, Anthropic live)."""

from __future__ import annotations

from pathlib import Path


class RecordedLLM:
    def __init__(self, recordings_dir: Path, log_path: Path) -> None:
        self.recordings_dir = recordings_dir
        self.log_path = log_path

    def classify(self, message_id: str, prompt: str) -> str:
        raise NotImplementedError

    def draft(self, message_id: str, prompt: str) -> str:
        raise NotImplementedError
