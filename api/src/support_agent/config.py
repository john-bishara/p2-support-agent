"""Settings (env) and policy (config/policy.yaml)."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]

# The synthetic fixtures (orders, inbox, held-out set) are dated around this day. It is used ONLY as an explicit
# override (SUPPORT_AGENT_REFERENCE_DATE, set by the tests, the eval, compose and demo_local); by default "today" is
# the real date (review finding 11).
FIXTURE_REFERENCE_DATE = date(2026, 12, 1)


def _today() -> date:
    return date.today()


def _env_reference_date() -> date | None:
    raw = os.environ.get("SUPPORT_AGENT_REFERENCE_DATE", "").strip()
    return date.fromisoformat(raw) if raw else None


INTENTS = (
    "order_status",
    "delivery_issue",
    "return_refund",
    "product_question",
    "complaint",
    "b2b_quote_request",
    "other",
)


@dataclass(frozen=True)
class Policy:
    refund_cap_eur: Decimal
    return_window_days: int
    free_shipping_threshold_eur: Decimal
    standard_shipping_eur: Decimal
    discounts_allowed: bool
    reference_date: date
    roles: dict[str, int]
    token_ttl_minutes: int


def load_policy(path: Path, reference_date: date | None = None) -> Policy:
    """reference_date = "today" for return-window checks: the override if given, else policy.yaml's
    reference_date if present, else the real date."""
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    configured = raw.get("reference_date")
    today = reference_date or (date.fromisoformat(str(configured)) if configured else _today())
    return Policy(
        refund_cap_eur=Decimal(str(raw["refund_cap_eur"])).quantize(Decimal("0.01")),
        return_window_days=int(raw["return_window_days"]),
        free_shipping_threshold_eur=Decimal(str(raw["free_shipping_threshold_eur"])).quantize(Decimal("0.01")),
        standard_shipping_eur=Decimal(str(raw["standard_shipping_eur"])).quantize(Decimal("0.01")),
        discounts_allowed=bool(raw["discounts_allowed"]),
        reference_date=today,
        roles={str(k): int(v) for k, v in raw["roles"].items()},
        token_ttl_minutes=int(raw["approval_token_ttl_minutes"]),
    )


@dataclass(frozen=True)
class Settings:
    mode: str = "offline"
    flow: str = "pipeline"  # pipeline (fixed tool calls, the default and baseline) or agent (the model picks tools)
    fixtures_dir: Path = PROJECT_ROOT / "fixtures"
    data_dir: Path = PROJECT_ROOT / "data"
    outbox_dir: Path = PROJECT_ROOT / "outbox"
    policy_file: Path = PROJECT_ROOT / "config" / "policy.yaml"
    live_model: str = "claude-haiku-5-5"
    # Model-based escalation second signal and claim check (semantic.py). Off by default: they add two model calls
    # per ticket, and only sets recorded with them on can be replayed with them on.
    semantic_checks: bool = False
    spend_cap_usd: float = 5.0
    spend_path: Path | None = None  # where measured live spend is summed; default data_dir/live_spend.json
    live_timeout_s: float = 60.0
    host_allowlist: tuple[str, ...] = field(
        default=("127.0.0.1:8002", "localhost:8002", "api:8002")
    )
    mode_note: str = ""
    reference_date: date | None = field(default_factory=_env_reference_date)
    # WhatsApp Cloud API webhook (mocked channel): app secret for X-Hub-Signature-256 and the verify token for the
    # GET handshake. Unset = the webhook refuses everything (fail closed).
    whatsapp_app_secret: str = ""
    whatsapp_verify_token: str = ""
    # Intercom (criterion D). Secrets only from the environment; empty = not configured.
    intercom_access_token: str = ""
    intercom_client_secret: str = ""
    intercom_admin_id: str = ""
    intercom_base_url: str = "https://api.intercom.io"
    # Shop backend (shop_client.build_shop_client): "fixtures" (default) or "woocommerce" (REST API, read-only key).
    shop_backend: str = "fixtures"
    woo_base_url: str = ""
    woo_consumer_key: str = ""
    woo_consumer_secret: str = ""
    woo_timeout_s: float = 10.0
    woo_allow_insecure_http: bool = False  # plain http to a non-loopback host only with this explicit opt-in
    # Public read-only demo (criterion F): forced offline, every change refused, per-IP rate limit. See DEPLOY.md.
    public_demo: bool = False
    rate_limit_per_min: int = 0  # 0 = off; requests per client IP per minute
    client_ip_header: str = ""  # e.g. "X-Forwarded-For" behind the demo's reverse proxy; empty = the socket peer
    # Login (auth.py). Hashes: "scrypt$salt$hash" from `python -m support_agent.auth hash`. A missing secret means a
    # random one per process (sessions end on restart). demo_logins=True enables the known local demo passwords.
    session_secret: str = ""
    agent_password_hash: str = ""
    supervisor_password_hash: str = ""
    demo_logins: bool = False
    cookie_secure: bool = False  # set True behind HTTPS

    @property
    def spend_file(self) -> Path:
        return self.spend_path or self.data_dir / "live_spend.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "support_agent.sqlite3"

    @property
    def llm_log_path(self) -> Path:
        return self.data_dir / "llm_requests.jsonl"

    def policy(self) -> Policy:
        return load_policy(self.policy_file, self.reference_date)

    def with_overrides(self, **kwargs: Any) -> Settings:
        return replace(self, **kwargs)


def _shop_backend(raw: str) -> str:
    value = raw.strip().lower() or "fixtures"
    if value not in ("fixtures", "woocommerce"):
        raise ValueError(f"SUPPORT_AGENT_SHOP_BACKEND must be fixtures or woocommerce, not {raw!r}")
    return value


def load_settings() -> Settings:
    """Read settings from the environment. Live mode needs ANTHROPIC_API_KEY, claude-cli mode needs the `claude` CLI
    on PATH (host only); otherwise the app runs offline and says why."""
    env = os.environ
    requested = env.get("SUPPORT_AGENT_MODE", "offline").strip().lower()
    mode, note = "offline", ""
    public_demo = env.get("SUPPORT_AGENT_PUBLIC_DEMO", "") == "1"
    if public_demo:
        # Never a paid call: the API key is not even looked at, and no live mode can be chosen.
        requested, note = "offline", "public read-only demo: scripted demo drafts only"
    if requested == "live":
        if env.get("ANTHROPIC_API_KEY"):
            mode = "live"
        else:
            note = "live mode requested but ANTHROPIC_API_KEY is not set: running offline"
    elif requested == "claude-cli":
        if shutil.which("claude"):
            mode = "claude-cli"
        else:
            note = "claude-cli mode requested but the claude CLI is not on PATH (e.g. in Docker): running offline"
    flow = env.get("SUPPORT_AGENT_FLOW", "pipeline").strip().lower()
    base = Settings()
    settings = base.with_overrides(
        mode=mode,
        mode_note=note,
        flow=flow if flow in ("pipeline", "agent") else "pipeline",
        fixtures_dir=Path(env.get("SUPPORT_AGENT_FIXTURES_DIR", str(base.fixtures_dir))),
        data_dir=Path(env.get("SUPPORT_AGENT_DATA_DIR", str(base.data_dir))),
        outbox_dir=Path(env.get("SUPPORT_AGENT_OUTBOX_DIR", str(base.outbox_dir))),
        policy_file=Path(env.get("SUPPORT_AGENT_POLICY_FILE", str(base.policy_file))),
        live_model=env.get("SUPPORT_AGENT_LIVE_MODEL", base.live_model),
        semantic_checks=env.get("SUPPORT_AGENT_SEMANTIC_CHECKS", "") == "1",
        spend_cap_usd=float(env.get("SUPPORT_AGENT_SPEND_CAP_USD", str(base.spend_cap_usd))),
        live_timeout_s=float(env.get("SUPPORT_AGENT_LIVE_TIMEOUT_S", str(base.live_timeout_s))),
        reference_date=_env_reference_date(),
        whatsapp_app_secret=env.get("SUPPORT_AGENT_WHATSAPP_APP_SECRET", ""),
        whatsapp_verify_token=env.get("SUPPORT_AGENT_WHATSAPP_VERIFY_TOKEN", ""),
        intercom_access_token=env.get("INTERCOM_ACCESS_TOKEN", ""),
        intercom_client_secret=env.get("INTERCOM_CLIENT_SECRET", ""),
        intercom_admin_id=env.get("INTERCOM_ADMIN_ID", ""),
        intercom_base_url=env.get("INTERCOM_BASE_URL", "https://api.intercom.io"),
        shop_backend=_shop_backend(env.get("SUPPORT_AGENT_SHOP_BACKEND", "fixtures")),
        woo_base_url=env.get("SUPPORT_AGENT_WOO_BASE_URL", "").strip(),
        woo_consumer_key=env.get("SUPPORT_AGENT_WOO_CONSUMER_KEY", "").strip(),
        woo_consumer_secret=env.get("SUPPORT_AGENT_WOO_CONSUMER_SECRET", "").strip(),
        woo_timeout_s=float(env.get("SUPPORT_AGENT_WOO_TIMEOUT_S", "10")),
        woo_allow_insecure_http=env.get("SUPPORT_AGENT_WOO_ALLOW_INSECURE_HTTP", "") == "1",
        session_secret=env.get("SUPPORT_AGENT_SESSION_SECRET", ""),
        agent_password_hash=env.get("SUPPORT_AGENT_AGENT_PASSWORD_HASH", ""),
        supervisor_password_hash=env.get("SUPPORT_AGENT_SUPERVISOR_PASSWORD_HASH", ""),
        demo_logins=env.get("SUPPORT_AGENT_DEMO_LOGINS", "") == "1",
        cookie_secure=env.get("SUPPORT_AGENT_COOKIE_SECURE", "") == "1",
    )
    if public_demo:  # no channel secrets, no demo passwords, no write-back on a public host
        settings = settings.with_overrides(
            public_demo=True, demo_logins=False, whatsapp_app_secret="", whatsapp_verify_token="",
            intercom_access_token="", intercom_client_secret="", intercom_admin_id="",
            shop_backend="fixtures", woo_consumer_key="", woo_consumer_secret="",
            rate_limit_per_min=int(env.get("SUPPORT_AGENT_RATE_LIMIT_PER_MIN", "60")),
            client_ip_header=env.get("SUPPORT_AGENT_CLIENT_IP_HEADER", ""))
    return settings
