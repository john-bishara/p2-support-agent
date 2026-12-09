"""Running the LLM injection judge over a turn's views: a per-session verdict cache and concurrent calls.

- **Cache.** Key `{prefix}:judgeverdict:{session_id}:{prompt sha256}:{model}:{sha256 of the exact text}`, value
  `<verdict>:<category>`. Never the text. Only parsed verdicts are kept, never a failure, so a text that could not be
  judged is judged again next turn. A changed prompt or model misses the cache. TTL: a session token's longest life.
  Redis down: judged without the cache (logged), never passed unjudged.
- **Calls.** The views not in the cache are judged concurrently (a TaskGroup: the first failure cancels the rest, the
  turn is refused anyway), each inside a `JudgeSlots` slot: at most P2V2_JUDGE_MAX_CONCURRENCY calls in flight per
  process, and at most P2V2_JUDGE_SESSION_MAX_CONCURRENCY per session, so a few sessions cannot hold every slot
  (re-review m3). The graph holds one `JudgeSlots`; waiting for a slot counts inside the turn's timeout. What each
  call used is tallied, so the graph can settle the judge's token budget: a finished or failed call reports its
  tokens; a call cut off by the timeout counts its full hold.
- **Budget.** The judge has its own per-session token budget, `judge_budget_id(session_id)`, apart from the chat
  budget; it never latches (judge fix round 1, controller ruling).
"""

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from functools import partial

import redis.asyncio as aioredis

from support_v2.agent.llm_judge import JudgeUnavailable, LlmJudge, Verdict, check_pair
from support_v2.core.jwt_auth import MAX_TTL_S
from support_v2.core.redis_guard import GuardrailUnavailable, guarded

log = logging.getLogger("support_v2.judge_scoring")


def judge_budget_id(session_id: str) -> str:
    """The judge's own per-session token budget (P2V2_JUDGE_TOKEN_BUDGET): `{prefix}:budget:judge:{session_id}`."""
    return f"judge:{session_id}"


def _hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class VerdictCache:
    def __init__(self, redis: aioredis.Redis, prefix: str, session_id: str, judge: LlmJudge, ttl_s: int = MAX_TTL_S):
        self.redis, self.ttl_s = redis, ttl_s
        prompt = judge.prompt_sha256.removeprefix("sha256:")
        self.base = f"{prefix}:judgeverdict:{session_id}:{prompt}:{judge.model}"

    def _key(self, text: str) -> str:
        return f"{self.base}:{_hex(text)}"

    async def get_many(self, texts: Sequence[str]) -> dict[str, Verdict]:
        if not texts:
            return {}
        try:
            values = await guarded(self.redis.mget([self._key(t) for t in texts]), "the judge verdict cache")
        except GuardrailUnavailable:
            log.warning("judge verdict cache unavailable (Redis): judging without it")
            return {}
        found: dict[str, Verdict] = {}
        for text, value in zip(texts, values, strict=True):
            raw = value.decode() if isinstance(value, bytes) else value
            label, _, category = (raw or "").partition(":")
            try:  # anything else, `benign` with an attack category included (review I2), is judged again
                found[text] = Verdict(*check_pair(label, category))
            except JudgeUnavailable:
                continue
        return found

    async def put(self, text: str, verdict: Verdict) -> None:
        try:
            value = f"{verdict.label}:{verdict.category}"
            await guarded(self.redis.set(self._key(text), value, ex=self.ttl_s), "the judge verdict cache")
        except GuardrailUnavailable:
            log.warning("judge verdict cache unavailable (Redis): verdict not kept")


@dataclass
class Tally:
    """What the calls of one turn used: tokens per text (None = unknown, cut off), and their cost."""

    tokens: dict[str, int | None] = field(default_factory=dict)
    cost_usd: float = 0.0


class JudgeSlots:
    """Judge calls in flight: at most `total` in the process and `per_session` per session. A call takes its
    session's slot first, then a process slot, so a session at its cap never holds a process slot while it waits."""

    def __init__(self, total: int, per_session: int) -> None:
        self._total = asyncio.Semaphore(total)  # binds to the running loop on first use, not here
        self._per_session = per_session
        self._sessions: dict[str, tuple[asyncio.Semaphore, list[int]]] = {}  # session -> (its slots, [users])

    @asynccontextmanager
    async def slot(self, session_id: str) -> AsyncIterator[None]:
        mine, users = self._sessions.setdefault(session_id, (asyncio.Semaphore(self._per_session), [0]))
        users[0] += 1
        try:
            async with mine, self._total:
                yield
        finally:
            users[0] -= 1
            if users[0] == 0:
                self._sessions.pop(session_id, None)  # no growth with the number of sessions ever seen


async def judge_all(
    judge: LlmJudge,
    texts: Sequence[str],
    cache: VerdictCache,
    tally: Tally,
    slot: Callable[[], AbstractAsyncContextManager[None]] | None = None,
) -> dict[str, Verdict]:
    """A verdict for every text (each judged once), or the first JudgeUnavailable. Fills `tally` as calls end."""
    if slot is None:  # no limit beyond one call per text
        slot = partial(JudgeSlots(len(texts) or 1, len(texts) or 1).slot, "")

    async def one(text: str) -> tuple[str, Verdict]:
        async with slot():
            return await call(text)

    async def call(text: str) -> tuple[str, Verdict]:
        tally.tokens[text] = None  # started; stays None if cancelled mid-call
        try:
            verdict = await judge.judge(text)
        except JudgeUnavailable as exc:
            tally.tokens[text], tally.cost_usd = exc.tokens, tally.cost_usd + exc.cost_usd
            raise
        tally.tokens[text], tally.cost_usd = verdict.tokens, tally.cost_usd + verdict.cost_usd
        await cache.put(text, verdict)
        return text, verdict

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(one(t)) for t in dict.fromkeys(texts)]
    except BaseExceptionGroup as group:  # the real failure type, not the group, reaches the graph's log
        first = next((e for e in group.exceptions if isinstance(e, Exception)), None)
        if first is None:
            raise
        raise first from None
    return dict(task.result() for task in tasks)
