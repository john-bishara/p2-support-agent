"""The FastAPI app. Run: `uvicorn support_v2.app:create_app --factory --host 0.0.0.0 --port 8022`.

`create_app(settings)` builds the routes; the lifespan builds the per-process objects once: database engine, Redis
client, embedder + policy cache, chat model and graph, ONE Langfuse Tracer (flushed and shut down on exit), the
simulated approval notifier and the webhook retry worker. Settings are read when the app is created, not on import.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from support_v2.agent.graph import build_graph
from support_v2.agent.learned_guard import InjectionScorer, LearnedGuard, default_weights
from support_v2.agent.llm import ChatModel, make_chat_model
from support_v2.agent.notifier import ApprovalNotifier, OutboxApprovalNotifier
from support_v2.api.v1 import admin, approvals, metrics, sessions
from support_v2.cache.embedder import Embedder, FastEmbedder
from support_v2.cache.faq import load_faq
from support_v2.cache.redis_policy_cache import PolicyCache
from support_v2.channels import whatsapp_webhook, ws_chat
from support_v2.channels.retry_worker import run_forever
from support_v2.channels.turns import ChannelDeps
from support_v2.core.clock import Clock
from support_v2.core.config import Settings, load_settings
from support_v2.core.log_redaction import install_log_redaction
from support_v2.core.redis_guard import DEFAULT_PREFIX, GuardrailUnavailable, guarded, make_redis
from support_v2.core.tracing import Tracer
from support_v2.db.session import make_engine, session_factory

log = logging.getLogger("support_v2.app")

HEALTH_TIMEOUT_S = 2.0
WARM_UP_QUESTION = "How long is the return window?"


@dataclass(frozen=True)
class AppOverrides:
    """Test seams. Production uses the defaults (live/offline model from settings, fastembed, worker on)."""

    chat_model: ChatModel | None = None
    embedder: Embedder | None = None
    learned_guard: InjectionScorer | None = None  # replaces the default (MiniLM head on the cache's embedder)
    notifier: ApprovalNotifier | None = None
    redis_prefix: str = DEFAULT_PREFIX
    run_retry_worker: bool = True


def create_app(settings: Settings | None = None, overrides: AppOverrides | None = None) -> FastAPI:
    settings = settings or load_settings()
    overrides = overrides or AppOverrides()
    install_log_redaction()
    app = FastAPI(title="support-agent v2", lifespan=_lifespan(settings, overrides))
    app.state.settings = settings
    for router in (approvals.router, admin.router, sessions.router, metrics.router, whatsapp_webhook.router):
        app.include_router(router)
    app.include_router(ws_chat.router)
    app.add_api_route("/api/health", health, methods=["GET"], tags=["health"])
    return app


def _lifespan(settings: Settings, overrides: AppOverrides) -> Any:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.database_url)
        redis = make_redis(settings.redis_url)
        tracer = Tracer(settings)  # one per process
        tasks: list[asyncio.Task[None]] = []
        try:
            embedder = overrides.embedder or FastEmbedder()
            cache = PolicyCache(
                redis,
                embedder,
                load_faq(settings.v1_fixtures_dir / "kb"),
                threshold=settings.cache_cosine,
                prefix=overrides.redis_prefix,
            )
            model = overrides.chat_model or make_chat_model(settings)  # live mode without a key fails here
            learned = _learned_guard(settings, overrides, embedder)
            if learned is not None and hasattr(learned, "warm"):
                # Load MiniLM before serving (review I3): no turn waits on, or times out during, the first load. A
                # weights/embedder mismatch stops the app here instead of refusing every turn later (M5).
                await asyncio.to_thread(learned.warm)
            graph = build_graph(
                model, cache, redis, settings, redis_prefix=overrides.redis_prefix, learned_guard=learned
            )
            notifier = overrides.notifier or OutboxApprovalNotifier(settings.approval_outbox_dir)
            factory = session_factory(engine)
            clock = Clock.for_settings(settings)
            deps = ChannelDeps(settings, factory, redis, graph, tracer, notifier, clock, overrides.redis_prefix)
            app.state.session_factory = factory
            app.state.redis = redis
            app.state.notifier = notifier
            app.state.channel = deps
            tasks.append(asyncio.create_task(_warm_up(cache)))
            if overrides.run_retry_worker:
                tasks.append(asyncio.create_task(run_forever(deps)))
            log.info("app ready: llm_mode=%s, reference_date=%s", settings.llm_mode, settings.reference_date)
            yield
        finally:
            for task in tasks:
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
            await tracer.aflush()
            tracer.shutdown()
            await redis.aclose()
            await engine.dispose()

    return lifespan


def _learned_guard(settings: Settings, overrides: AppOverrides, embedder: Embedder) -> InjectionScorer | None:
    """The learned injection layer (E3) on the SAME embedder instance as the policy cache: one model in memory."""
    if not settings.learned_guard:
        log.info("learned injection guard off (P2V2_LEARNED_GUARD=0)")
        return None
    return overrides.learned_guard or LearnedGuard(default_weights(), embedder)


async def _warm_up(cache: PolicyCache) -> None:
    """Build the semantic index in the background (fastembed downloads its model on first use); never fatal."""
    try:
        await cache.best_match(WARM_UP_QUESTION, "en")
    except Exception as exc:
        log.warning("policy cache warm-up failed (first cache lookups will retry): %s", type(exc).__name__)


async def health(request: Request) -> JSONResponse:
    deps: ChannelDeps = request.app.state.channel
    db = await _check_db(deps)
    try:
        await guarded(deps.redis.ping(), "health check", timeout_s=HEALTH_TIMEOUT_S)
        redis_state = "ok"
    except GuardrailUnavailable:
        redis_state = "unavailable"
    ok = db == "ok" and redis_state == "ok"
    body = {"status": "ok" if ok else "degraded", "db": db, "redis": redis_state}
    return JSONResponse(body, status_code=200 if ok else 503)


async def _check_db(deps: ChannelDeps) -> str:
    try:
        async with asyncio.timeout(HEALTH_TIMEOUT_S), deps.session_factory() as session:
            await session.execute(text("SELECT 1"))
        return "ok"
    except Exception as exc:
        log.warning("health: database check failed: %s", type(exc).__name__)
        return "unavailable"
