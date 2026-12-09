"""The FastAPI app. Run: `uvicorn support_v2.app:create_app --factory --host 0.0.0.0 --port 8022`.

`create_app(settings)` builds the routes; the lifespan builds the per-process objects once: database engine, Redis
client, exact policy cache, chat model and graph (with the learned injection guard, ON by default, loaded and
sha256-checked before serving), ONE Langfuse Tracer (flushed and shut down on exit), the auth throttle, the simulated
approval notifier and the webhook retry worker. Settings are read when the app is created, not on import.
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
from support_v2.agent.learned_guard import InjectionScorer
from support_v2.agent.llm import ChatModel, make_chat_model
from support_v2.agent.llm_judge import LlmJudge, make_judge
from support_v2.agent.notifier import ApprovalNotifier, OutboxApprovalNotifier
from support_v2.agent.wolf_guard import RecordedWolf, WolfGuard
from support_v2.api.v1 import admin, approvals, metrics, sessions
from support_v2.cache.faq import load_faq
from support_v2.cache.redis_policy_cache import PolicyCache
from support_v2.channels import whatsapp_webhook, ws_chat
from support_v2.channels.push import PushHub
from support_v2.channels.retry_worker import run_forever
from support_v2.channels.turns import ChannelDeps
from support_v2.core.auth_throttle import AuthThrottle, fingerprint_key_from
from support_v2.core.clock import Clock
from support_v2.core.config import Settings, load_settings
from support_v2.core.json_logging import configure_logging
from support_v2.core.log_redaction import install_log_redaction
from support_v2.core.redis_guard import DEFAULT_PREFIX, GuardrailUnavailable, guarded, make_redis
from support_v2.core.startup_safety import assert_safe_to_start, is_public
from support_v2.core.tracing import Tracer
from support_v2.db.session import make_engine, session_factory

log = logging.getLogger("support_v2.app")

HEALTH_TIMEOUT_S = 2.0


@dataclass(frozen=True)
class AppOverrides:
    """Test seams. Production uses the defaults (live/offline model from settings, Wolf guard, worker on)."""

    chat_model: ChatModel | None = None
    learned_guard: InjectionScorer | None = None  # replaces the default (WolfGuard on P2V2_GUARD_MODEL_DIR)
    llm_judge: LlmJudge | None = None  # replaces the default (make_judge: off, replay or the live Haiku judge)
    notifier: ApprovalNotifier | None = None
    redis_prefix: str = DEFAULT_PREFIX
    run_retry_worker: bool = True


def create_app(settings: Settings | None = None, overrides: AppOverrides | None = None) -> FastAPI:
    settings = settings or load_settings()
    assert_safe_to_start(settings)  # SA-04/05/20/23: unsafe defaults stop the start, before any route exists
    overrides = overrides or AppOverrides()
    install_log_redaction()
    configure_logging()
    docs: dict[str, Any] = {"docs_url": None, "redoc_url": None, "openapi_url": None} if is_public(settings) else {}
    app = FastAPI(title="support-agent v2", lifespan=_lifespan(settings, overrides), **docs)  # SA-16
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
            cache = PolicyCache(redis, load_faq(settings.v1_fixtures_dir / "kb"), prefix=overrides.redis_prefix)
            model = overrides.chat_model or make_chat_model(settings)  # live mode without a key fails here
            learned = _learned_guard(settings, overrides)
            if learned is not None and hasattr(learned, "warm"):
                # Load the model before serving (review I3): no turn waits on, or times out during, the first load.
                # A missing folder, a sha256 mismatch or a load error stops the app here (M5): never rules only.
                await asyncio.to_thread(learned.warm)
            # A changed judge prompt, a missing replay recording or live mode without a key stops the app here.
            judge = overrides.llm_judge if overrides.llm_judge is not None else make_judge(settings)
            graph = build_graph(
                model,
                cache,
                redis,
                settings,
                redis_prefix=overrides.redis_prefix,
                learned_guard=learned,
                llm_judge=judge,
            )
            notifier = overrides.notifier or OutboxApprovalNotifier(
                settings.approval_outbox_dir, settings.mailbox_dir()
            )
            factory = session_factory(engine)
            clock = Clock.for_settings(settings)
            deps = ChannelDeps(settings, factory, redis, graph, tracer, notifier, clock, overrides.redis_prefix)
            app.state.session_factory = factory
            app.state.redis = redis
            app.state.notifier = notifier
            app.state.auth_throttle = AuthThrottle(
                redis, factory, overrides.redis_prefix, fingerprint_key=fingerprint_key_from(settings.jwt_secret)
            )
            app.state.channel = deps
            hub = PushHub(redis, overrides.redis_prefix)  # one Redis subscription for every chat socket
            app.state.push_hub = hub
            tasks.append(asyncio.create_task(hub.run()))
            if overrides.run_retry_worker:
                tasks.append(asyncio.create_task(run_forever(deps)))
            log.info(
                "app ready: llm_mode=%s, llm_judge=%s, reference_date=%s",
                settings.llm_mode,
                settings.judge_mode(),
                settings.reference_date,
            )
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


def _learned_guard(settings: Settings, overrides: AppOverrides) -> InjectionScorer | None:
    """The learned injection layer (guard v3, Wolf small; ON by default). Off only with P2V2_LEARNED_GUARD=0."""
    if settings.learned_guard == "off":
        log.warning("learned injection guard OFF (P2V2_LEARNED_GUARD=0): rules only")
        return None
    if overrides.learned_guard is not None:
        return overrides.learned_guard
    if settings.learned_guard == "replay":  # CI/E2E: recorded real scores; an unseen text raises -> turn refused
        log.warning("learned injection guard in REPLAY mode (P2V2_LEARNED_GUARD=replay): recorded scores only")
        return RecordedWolf.load_for_replay()
    return WolfGuard(settings.guard_model_path(), verify_cache=settings.guard_verify_cache)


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
