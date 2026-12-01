"""PII masking."""

from __future__ import annotations

from collections.abc import Iterable


def mask(text: str, names: Iterable[str] = ()) -> str:
    raise NotImplementedError
