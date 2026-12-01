"""Evaluation harness."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def run_eval(settings: Any, out_path: Path) -> dict[str, Any]:
    raise NotImplementedError
