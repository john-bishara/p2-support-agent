"""SQLite storage."""

from __future__ import annotations

from pathlib import Path


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
