"""FastAPI dependency providers. The app factory (`support_v2.app.create_app`) puts these objects on `app.state`."""

from fastapi import Request

from support_v2.agent.notifier import ApprovalNotifier
from support_v2.core.config import Settings
from support_v2.domain.tx import SessionFactory


def get_session_factory(request: Request) -> SessionFactory:
    factory: SessionFactory = request.app.state.session_factory
    return factory


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_notifier(request: Request) -> ApprovalNotifier:
    notifier: ApprovalNotifier = request.app.state.notifier
    return notifier


async def limit_demo_address(request: Request) -> None:
    """SA-20: demo logins and the WhatsApp simulator, at most P2V2_DEMO_RPM_PER_ADDRESS per minute per client address
    (Redis `{prefix}:rl:demo:<keyed HMAC of the address>`). 429 past it; Redis down -> 503 (fail closed)."""
    from fastapi import HTTPException

    from support_v2.cache.rate_limiter import allow_request
    from support_v2.core.auth_throttle import client_address, fingerprint, fingerprint_key_from
    from support_v2.core.redis_guard import GuardrailUnavailable

    channel = getattr(request.app.state, "channel", None)
    if channel is None:  # minimal test apps without Redis
        return
    settings = get_settings(request)
    key = "demo:" + fingerprint(client_address(request), fingerprint_key_from(settings.jwt_secret))
    try:
        allowed = await allow_request(
            channel.redis, key, limit=settings.demo_rpm_per_address, prefix=channel.redis_prefix
        )
    except GuardrailUnavailable:
        raise HTTPException(503, "service unavailable: retry in a moment", headers={"Retry-After": "5"}) from None
    if not allowed:
        raise HTTPException(429, "too many demo requests from this address: retry in a minute",
                            headers={"Retry-After": "60"})  # fmt: skip
