"""Refuse to start with unsafe defaults (security audit SA-04, SA-05, SA-16, SA-20, SA-23).

`assert_safe_to_start(settings)` runs in `create_app`, before any route exists. Errors name the setting, never its
value.

- **Where are we?** `P2V2_LISTEN_HOST` says where the api can be reached: the uvicorn `--host`, or for a container the
  host side of its published port. The app cannot see either by itself, so an unset or non-loopback value counts as a
  PUBLIC host. `P2V2_PUBLIC_DEPLOY=1` forces public too. So the public-deploy checks are automatic unless the operator
  states loopback.
- **Demo mode** (`P2V2_DEMO=1`) allows the published dev secrets, the dev database password, a frozen business date
  and demo login; it is refused on a public host.
- **Outside demo mode** every published or default secret stops the start: the JWT placeholders, the dev database
  password; demo login is refused.
- **Every host**: a set P2V2_ADMIN_TOKEN, P2V2_APPROVER_SIGNING_KEY or P2V2_WHATSAPP_APP_SECRET shorter than 32
  bytes is refused (a short ops bearer can be guessed online; a short approver key would make every approver call
  fail with 500).
- **Public host**: additionally a Redis URL without a password, benchmark mode and a frozen business date are
  refused (`create_app` also turns the OpenAPI docs off there).
- **Frozen business date** (`P2V2_REFERENCE_DATE`) only in demo or benchmark mode; production uses the clock.
- **Live model plus demo login** (anyone may spend the cap) only with `P2V2_DEMO_LIVE_ALLOWED=1`.
- **LLM injection judge**: live mode with the judge off only with `P2V2_LLM_JUDGE_OFF_ALLOWED=1` (live never runs
  with the judge silently off); judge replay (recorded verdicts) only with P2V2_DEMO=1 or P2V2_BENCHMARK=1.
- **Warned, not refused**: the learned injection guard off (`P2V2_LEARNED_GUARD=0`) on a public host.
"""

import ipaddress
import logging
import os

from sqlalchemy.engine import make_url

from support_v2.core.config import PUBLISHED_JWT_PLACEHOLDERS, Settings
from support_v2.core.jwt_auth import MIN_SECRET_BYTES

# Default secrets published in this repository (docker-compose.yml, .env.example, the code defaults).
log = logging.getLogger("support_v2.startup")

DEV_DATABASE_PASSWORDS = frozenset({"p2v2"})  # pragma: allowlist secret
_LOOPBACK_NAMES = {"localhost", "ip6-localhost"}


class UnsafeStartup(RuntimeError):
    """The configuration is not safe for where the api runs. The message names settings, never values."""


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    name = host.strip().strip("[]").lower()
    if name in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def is_public(settings: Settings) -> bool:
    return settings.public_deploy or not is_loopback(settings.listen_host)


def _url_password(url: str) -> str | None:
    try:
        return make_url(url).password
    except Exception:  # an unparsable URL fails later with its own error; here it simply has no known password
        return None


def _redis_has_password(url: str) -> bool:
    try:
        parsed = make_url(url.replace("rediss://", "redis://", 1))
    except Exception:
        return False
    return bool(parsed.password)


def problems(settings: Settings) -> list[str]:
    """Every reason the configuration may not start (empty = safe)."""
    public = is_public(settings)
    found: list[str] = []
    if settings.demo and public:
        found.append("P2V2_DEMO=1 is allowed only on loopback (set P2V2_LISTEN_HOST=127.0.0.1 for a local demo)")
    if settings.demo_login and not settings.demo:
        found.append("P2V2_DEMO_LOGIN=1 needs P2V2_DEMO=1 (a local demo): it issues tokens for any demo customer")
    if not settings.demo:
        found += _default_secrets(settings)
    if settings.reference_date is not None and not (settings.demo or settings.benchmark):
        found.append("P2V2_REFERENCE_DATE (a frozen business date) applies only with P2V2_DEMO=1 or P2V2_BENCHMARK=1")
    if settings.learned_guard == "replay" and not (settings.demo or settings.benchmark):
        found.append(
            "P2V2_LEARNED_GUARD=replay (recorded scores, CI and E2E only) needs P2V2_DEMO=1 or P2V2_BENCHMARK=1"
        )
    found += _judge_mode(settings)
    found += _short_secrets(settings)
    if public:
        found += _public_host(settings)
    if settings.llm_mode == "live" and settings.demo_login and not settings.demo_live_allowed:
        found.append(
            "P2V2_LLM_MODE=live with P2V2_DEMO_LOGIN=1 lets anyone spend the cap: set P2V2_DEMO_LIVE_ALLOWED=1"
        )
    elif settings.judge_mode() == "on" and settings.demo_login and not settings.demo_live_allowed:
        found.append(  # judge review I7: the judge's calls are paid and send masked text to Anthropic
            "P2V2_LLM_JUDGE=on with P2V2_DEMO_LOGIN=1 lets anyone spend the judge cap: set P2V2_DEMO_LIVE_ALLOWED=1"
        )
    return found


def _default_secrets(settings: Settings) -> list[str]:
    found = []
    if settings.jwt_secret in PUBLISHED_JWT_PLACEHOLDERS:
        found.append("P2V2_JWT_SECRET is a published placeholder: set a random one (or P2V2_DEMO=1 on loopback)")
    if _url_password(settings.database_url) in DEV_DATABASE_PASSWORDS:
        found.append("P2V2_DATABASE_URL uses the published dev database password (or set P2V2_DEMO=1 on loopback)")
    return found


def _judge_mode(settings: Settings) -> list[str]:
    mode = settings.judge_mode()
    if mode == "off" and settings.llm_mode == "live" and not settings.llm_judge_off_allowed:
        return ["P2V2_LLM_MODE=live with P2V2_LLM_JUDGE=off runs without the LLM injection judge: turn it on, or set "
                "P2V2_LLM_JUDGE_OFF_ALLOWED=1 to accept that"]  # fmt: skip
    if mode == "on" and settings.llm_mode == "offline" and not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        # re-review m7: it would start, then refuse every turn
        return ["P2V2_LLM_JUDGE=on needs ANTHROPIC_API_KEY in the environment (offline mode does not check it)"]
    if mode == "replay" and not (settings.demo or settings.benchmark):
        return ["P2V2_LLM_JUDGE=replay (recorded verdicts, CI and demo only) needs P2V2_DEMO=1 or P2V2_BENCHMARK=1"]
    return []


def _short_secrets(settings: Settings) -> list[str]:
    found = []
    named = (
        ("P2V2_ADMIN_TOKEN", settings.admin_token),
        ("P2V2_WHATSAPP_APP_SECRET", settings.whatsapp_app_secret),
        ("P2V2_APPROVER_SIGNING_KEY", settings.approver_signing_key),
    )
    for name, value in named:
        if value is not None and len(value.encode()) < MIN_SECRET_BYTES:
            found.append(
                f"{name} must be at least {MIN_SECRET_BYTES} bytes when set; "
                'make one with: python -c "import secrets; print(secrets.token_hex(32))"'
            )
    return found


def _public_host(settings: Settings) -> list[str]:
    found = []
    if not _redis_has_password(settings.redis_url):
        found.append("P2V2_REDIS_URL has no password: Redis holds the guardrail state; use requirepass or ACL users")
    if settings.benchmark:
        found.append("P2V2_BENCHMARK=1 (frozen business date for offline runs) is refused on a public host")
    return found


def warnings(settings: Settings) -> list[str]:
    """Allowed, but said out loud at start-up."""
    if settings.learned_guard == "off" and is_public(settings):
        return ["P2V2_LEARNED_GUARD=0 on a public host: injection screening is rules only (the side-effect controls "
                "still hold, docs/v2/SIDE-EFFECTS.md)"]  # fmt: skip
    return []


def assert_safe_to_start(settings: Settings) -> None:
    for warning in warnings(settings):
        log.warning("start-up: %s", warning)
    found = problems(settings)
    if found:
        raise UnsafeStartup("refusing to start: " + "; ".join(found))
