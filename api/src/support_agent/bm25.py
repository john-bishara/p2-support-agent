"""Pure-Python BM25."""

from __future__ import annotations


def tokenize(text: str) -> list[str]:
    raise NotImplementedError


class BM25Index:
    def __init__(self, docs: list[tuple[str, str]]) -> None:
        self.docs = docs

    def search(self, query: str, k: int = 3) -> list[tuple[str, float]]:
        raise NotImplementedError
