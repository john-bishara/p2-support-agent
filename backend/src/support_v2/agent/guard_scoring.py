"""Scoring for the learned injection layer: a per-session score cache and one small thread pool (re-review Minor 5).

- **Cache.** Key `{prefix}:guardscore:{session_id}:{revision}:{sha256 of the exact text}`, value the score. Never the
  text, never a verdict (the threshold may change). Only for a scorer that declares a model `revision` (Wolf and its
  replay); an unversioned scorer is scored every time. TTL: a session token's longest life. Each score is written
  as soon as it is computed, so a turn that times out still leaves its finished work for the next one. Redis down:
  scored without the cache (logged), never passed unscored.
- **Pool.** GUARD_WORKERS threads for every session. One job per text: when a turn's timeout cancels the wait, the
  texts still queued are dropped (a queued future is cancelled), and at most GUARD_WORKERS scorings keep running.
  Work that overran its turn therefore cannot pile up behind new turns.
- **Fast lane** (re-review 2, MUST-FIX 3). Texts of at most FAST_LANE_CHARS characters (a customer's question, and
  the join of a normal chat history with it) go to their own FAST_WORKERS thread, so such a turn does not queue
  behind other sessions' texts near the input cap (measured before: 0.31 s alone, 4.67 s next to eight heavy
  sessions). Measured on CPU: about 0.02 s for 100 characters, 0.2 s for 1,500, 1 s for 4,000. Longer texts keep
  their own bounded pool. Limits: a turn whose views pass 1,500 characters (a long history) waits in the long pool;
  the fast lane can be crowded with texts of up to 1,500 characters (0.2 s each). Threads in all: 3.
"""

import asyncio
import logging
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

import redis.asyncio as aioredis

from support_v2.agent.learned_guard import InjectionScorer, text_key
from support_v2.core.jwt_auth import MAX_TTL_S
from support_v2.core.redis_guard import GuardrailUnavailable, guarded

log = logging.getLogger("support_v2.guard_scoring")

GUARD_WORKERS = 2
FAST_WORKERS = 1
FAST_LANE_CHARS = 1500
_POOL = ThreadPoolExecutor(max_workers=GUARD_WORKERS, thread_name_prefix="learned-guard")
_FAST_POOL = ThreadPoolExecutor(max_workers=FAST_WORKERS, thread_name_prefix="learned-guard-fast")


class ScoreCache:
    def __init__(
        self, redis: aioredis.Redis, prefix: str, session_id: str, revision: str | None, ttl_s: int = MAX_TTL_S
    ) -> None:
        self.redis, self.revision, self.ttl_s = redis, revision, ttl_s
        self.base = f"{prefix}:guardscore:{session_id}:{revision}"

    def _key(self, text: str) -> str:
        return f"{self.base}:{text_key(text).removeprefix('sha256:')}"

    async def get_many(self, texts: Sequence[str]) -> dict[str, float]:
        if self.revision is None or not texts:
            return {}
        try:
            values = await guarded(self.redis.mget([self._key(t) for t in texts]), "the guard score cache")
        except GuardrailUnavailable:
            log.warning("guard score cache unavailable (Redis): scoring without it")
            return {}
        return {t: float(v) for t, v in zip(texts, values, strict=True) if v is not None}

    async def put(self, text: str, score: float) -> None:
        if self.revision is None:
            return
        try:
            await guarded(self.redis.set(self._key(text), repr(score), ex=self.ttl_s), "the guard score cache")
        except GuardrailUnavailable:
            log.warning("guard score cache unavailable (Redis): score not kept")


async def score_all(scorer: InjectionScorer, texts: Sequence[str], cache: ScoreCache) -> list[float]:
    """The score of every text, in order: from the cache, else computed in a pool (one job per text; short texts in
    the fast lane)."""
    known = await cache.get_many(texts)
    loop = asyncio.get_running_loop()
    for text in texts:
        if text not in known:
            pool = _FAST_POOL if len(text) <= FAST_LANE_CHARS else _POOL
            known[text] = await loop.run_in_executor(pool, scorer.score, text)
            await cache.put(text, known[text])
    return [known[t] for t in texts]
