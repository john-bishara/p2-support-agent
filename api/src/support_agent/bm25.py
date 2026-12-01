"""Pure-Python BM25 (Okapi) with a DE/EN tokeniser that folds umlauts."""

from __future__ import annotations

import math
import re
from collections import Counter

_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower().translate(_FOLD))


def _stem(token: str) -> str:
    """Very light suffix stripping so 'Tagen'/'Tage' and 'returns'/'return' meet."""
    for suffix in ("en", "es", "e", "n", "s"):
        if len(token) > 4 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


class BM25Index:
    def __init__(self, docs: list[tuple[str, str]], k1: float = 1.5, b: float = 0.75) -> None:
        self.ids = [d[0] for d in docs]
        self.k1, self.b = k1, b
        self.tfs = [Counter(_stem(t) for t in tokenize(text)) for _, text in docs]
        self.lengths = [sum(tf.values()) for tf in self.tfs]
        self.avgdl = (sum(self.lengths) / len(self.lengths)) if self.lengths else 0.0
        df: Counter[str] = Counter()
        for tf in self.tfs:
            df.update(tf.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 3) -> list[tuple[str, float]]:
        terms = [_stem(t) for t in tokenize(query)]
        scores: list[tuple[str, float]] = []
        for doc_id, tf, dl in zip(self.ids, self.tfs, self.lengths, strict=True):
            score = 0.0
            for t in terms:
                f = tf.get(t, 0)
                if not f:
                    continue
                denom = f + self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1))
                score += self.idf.get(t, 0.0) * f * (self.k1 + 1) / denom
            if score > 0:
                scores.append((doc_id, score))
        scores.sort(key=lambda x: (-x[1], x[0]))
        return scores[:k]
