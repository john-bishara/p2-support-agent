"""Policy cache: an exact match in Redis (SHA-256 of language + normalised masked text) -> a FAQ id.

Safety (DESIGN.md ruling 4): only general policy answers are cached. `cacheable` refuses any text that names an order,
tracking id, slot, amount, e-mail or masked name, so one customer's data can never be served to another. `store_exact`
takes a `FaqEntry`, never free text, and the exact key maps to a FAQ id (the answer is always read from the FAQ).

There is no semantic (embedding) tier: at the fixed cosine 0.94 it served 0/16 dev and 0/30 held-out questions
(docs/v2/eval/cache.json), and the held-out split is spent, so a re-tuned tier could not be measured honestly. It was
removed on 2026-12-08 (DECISIONS "Semantic cache tier removed"). Questions that are not exact repeats go to the
knowledge-base answer, which quotes a verified passage.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Literal

import redis.asyncio as aioredis
from support_agent.grounding import extract_facts  # type: ignore[import-untyped, unused-ignore]

from support_v2.cache.faq import FaqEntry
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.core.redis_guard import DEFAULT_PREFIX, guarded

EXACT_TTL_S = 24 * 3600
_SLOT = re.compile(r"\b(?:slot|termin)\w*\s*[:#]?\s*\d", re.I)
_MONEY = re.compile(r"(?:€|(?<![a-z])eur(?:o|os)?(?![a-z]))\s*\d|\d\s*(?:€|(?<![a-z])eur(?:o|os)?(?![a-z]))", re.I)
_PLACEHOLDER = re.compile(r"\[[A-Z_]{2,}\]")
_LONG_NUMBER = re.compile(r"\d{4,}")  # order/phone/tracking-like digit runs
_BARE_AMOUNT = re.compile(r"\d+[.,]\d{2}\b")  # 49,90 / 49.90 without a currency sign


@dataclass(frozen=True)
class CacheHit:
    kind: Literal["exact"]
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


def normalise(text: str) -> str:
    return " ".join(text.lower().split())


class PolicyCache:
    def __init__(self, redis: aioredis.Redis, faq: list[FaqEntry], prefix: str = DEFAULT_PREFIX) -> None:
        self._redis = redis
        self._faq = {e.id: e for e in faq}
        self._prefix = prefix

    def _key(self, masked_text: str, lang: str) -> str:
        sha = hashlib.sha256(f"{lang}\n{normalise(masked_text)}".encode()).hexdigest()
        return f"{self._prefix}:cache:exact:{sha}"

    async def lookup(self, masked_text: str, lang: str) -> CacheHit | None:
        """Exact match only. None for any text that is not `cacheable`, without touching Redis."""
        if not cacheable(masked_text):
            return None
        raw = await guarded(self._redis.get(self._key(masked_text, lang)), "the policy cache")
        if raw is None:
            return None
        entry = self._faq.get(_faq_id(raw))
        if entry is None or entry.lang != lang:
            return None
        return CacheHit("exact", entry.answer, entry.id, 1.0)

    async def store_exact(self, masked_text: str, entry: FaqEntry) -> None:
        """Remember that this exact (normalised) question maps to a FAQ entry. Only FAQ answers, never free text."""
        if entry.id not in self._faq or not cacheable(masked_text):
            return
        value = json.dumps({"faq_id": entry.id})
        await guarded(self._redis.set(self._key(masked_text, entry.lang), value, ex=EXACT_TTL_S), "the policy cache")
