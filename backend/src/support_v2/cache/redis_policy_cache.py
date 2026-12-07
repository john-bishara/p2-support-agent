"""Policy cache: exact SHA-256 match in Redis, then a semantic match against FAQ embeddings held in process.

Safety (DESIGN.md ruling 4): only general policy answers are cached. `cacheable` refuses any text that names an order,
tracking id, slot, amount, e-mail or masked name, so one customer's data can never be served to another. `store_exact`
takes a `FaqEntry`, never free text, and the exact key maps to a FAQ id (the answer is always read from the FAQ).
"""

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Literal

import numpy as np
import redis.asyncio as aioredis
from support_agent.grounding import extract_facts  # type: ignore[import-untyped, unused-ignore]

from support_v2.cache.embedder import Embedder
from support_v2.cache.faq import FaqEntry
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.core.redis_guard import DEFAULT_PREFIX, guarded

EXACT_TTL_S = 24 * 3600
_SLOT = re.compile(r"\b(?:slot|termin)\w*\s*[:#]?\s*\d", re.I)
_MONEY = re.compile(r"(?:€|(?<![a-z])eur(?:o|os)?(?![a-z]))\s*\d|\d\s*(?:€|(?<![a-z])eur(?:o|os)?(?![a-z]))", re.I)
_PLACEHOLDER = re.compile(r"\[[A-Z_]{2,}\]")
_LONG_NUMBER = re.compile(r"\d{4,}")  # order/phone/tracking-like digit runs
_BARE_AMOUNT = re.compile(r"\d+[.,]\d{2}\b")  # 49,90 / 49.90 without a currency sign
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
EmbedMode = Literal["heading_passage", "heading", "sentences"]


@dataclass(frozen=True)
class CacheHit:
    kind: Literal["exact", "semantic"]
    answer: str
    faq_id: str
    score: float


def cacheable(text: str) -> bool:
    """True only for a general question: no order/tracking id, e-mail, slot, amount or placeholder; not oversized."""
    if len(text) > MAX_INPUT_CHARS:
        return False
    if "@" in text or _SLOT.search(text) or _MONEY.search(text) or _PLACEHOLDER.search(text):
        return False
    if _LONG_NUMBER.search(text) or _BARE_AMOUNT.search(text):
        return False
    facts = extract_facts(text)
    return not (facts.order_ids or facts.tracking_ids or facts.amounts or facts.foreign_amounts)


def _faq_id(raw: str | bytes) -> str:
    """FAQ id from a stored value; a corrupt or foreign value counts as a miss (empty id)."""
    try:
        data = json.loads(raw)
    except ValueError:
        return ""
    value = data.get("faq_id") if isinstance(data, dict) else None
    return value if isinstance(value, str) else ""


def index_texts(entry: FaqEntry, mode: EmbedMode) -> list[str]:
    """Texts embedded for one FAQ entry. Each text points back to the same entry (answer = the full passage)."""
    if mode == "heading":
        return [entry.question]
    if mode == "sentences":
        return [s.strip() for s in _SENTENCE.split(entry.answer) if s.strip()] or [entry.answer]
    return [f"{entry.question} {entry.answer}"]


def normalise(text: str) -> str:
    return " ".join(text.lower().split())


class PolicyCache:
    def __init__(
        self,
        redis: aioredis.Redis,
        embedder: Embedder,
        faq: list[FaqEntry],
        threshold: float = 0.94,
        prefix: str = DEFAULT_PREFIX,
        embed_mode: EmbedMode = "heading_passage",
    ) -> None:
        self._embed_mode = embed_mode
        self._redis = redis
        self._embedder = embedder
        self._faq = {e.id: e for e in faq}
        self._entries = faq
        self._threshold = threshold
        self._prefix = prefix
        self._vectors: dict[str, tuple[list[FaqEntry], np.ndarray]] | None = None
        self._lock = asyncio.Lock()

    def _key(self, masked_text: str, lang: str) -> str:
        sha = hashlib.sha256(f"{lang}\n{normalise(masked_text)}".encode()).hexdigest()
        return f"{self._prefix}:cache:exact:{sha}"

    async def lookup(self, masked_text: str, lang: str) -> CacheHit | None:
        """Exact then semantic. None for any text that is not `cacheable`, without touching Redis or the embedder."""
        if not cacheable(masked_text):
            return None
        raw = await guarded(self._redis.get(self._key(masked_text, lang)), "the policy cache")
        if raw is not None:
            entry = self._faq.get(_faq_id(raw))
            if entry is not None and entry.lang == lang:
                return CacheHit("exact", entry.answer, entry.id, 1.0)
        return await self.semantic_lookup(masked_text, lang)

    async def semantic_lookup(self, masked_text: str, lang: str) -> CacheHit | None:
        """Semantic part only (no Redis); same-language FAQ entries only, hit needs cosine >= threshold."""
        best = await self.best_match(masked_text, lang)
        if best is None or best[1] < self._threshold:
            return None
        return CacheHit("semantic", best[0].answer, best[0].id, best[1])

    async def best_match(self, masked_text: str, lang: str) -> tuple[FaqEntry, float] | None:
        """Closest same-language FAQ entry and its cosine, or None (not cacheable / no entries). For measuring."""
        if not cacheable(masked_text):
            return None
        entries, matrix = (await self._index()).get(lang, ([], np.zeros((0, 0), dtype=np.float32)))
        if not entries:
            return None
        query = await asyncio.to_thread(self._embedder.embed, [masked_text])
        scores = matrix @ query[0]
        best = int(np.argmax(scores))
        return entries[best], float(scores[best])

    async def store_exact(self, masked_text: str, entry: FaqEntry) -> None:
        """Remember that this exact (normalised) question maps to a FAQ entry. Only FAQ answers, never free text."""
        if entry.id not in self._faq or not cacheable(masked_text):
            return
        value = json.dumps({"faq_id": entry.id})
        await guarded(self._redis.set(self._key(masked_text, entry.lang), value, ex=EXACT_TTL_S), "the policy cache")

    async def _index(self) -> dict[str, tuple[list[FaqEntry], np.ndarray]]:
        async with self._lock:
            if self._vectors is None:
                rows = [(e, t) for e in self._entries for t in index_texts(e, self._embed_mode)]
                texts = [t for _, t in rows]
                vectors = await asyncio.to_thread(self._embedder.embed, texts) if texts else np.zeros((0, 0))
                index: dict[str, tuple[list[FaqEntry], np.ndarray]] = {}
                for lang in {e.lang for e in self._entries}:
                    idx = [i for i, (e, _) in enumerate(rows) if e.lang == lang]
                    index[lang] = ([rows[i][0] for i in idx], vectors[idx])
                self._vectors = index
            return self._vectors
