"""Settings for the v2 backend. All values come from P2V2_* environment variables."""

import os
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from support_v2.core.jwt_auth import MIN_SECRET_BYTES

REPO_ROOT = Path(__file__).resolve().parents[4]

# Secrets published in this repository (compose's dev fallback, .env.example's placeholder): anyone can forge session
# JWTs with them, so P2V2_PUBLIC_DEPLOY=1 refuses them. test_config checks this list against both files.
PUBLISHED_JWT_PLACEHOLDERS = frozenset(
    {
        "dev-only-change-me-not-a-real-secret-32b",  # pragma: allowlist secret
        "change-me-to-a-random-string-of-at-least-32-bytes",  # pragma: allowlist secret
    }
)


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class MissingApiKeyError(RuntimeError):
    """Raised when live mode is used without an Anthropic API key."""


class Settings(BaseSettings):
    # hide_input_in_errors: a validation error must never print a secret's value.
    # env_ignore_empty: docker-compose passes an unset `${VAR:-}` as "", which must mean unset (the safe default).
    model_config = SettingsConfigDict(
        env_prefix="P2V2_", extra="ignore", hide_input_in_errors=True, env_ignore_empty=True
    )

    database_url: str = "postgresql+asyncpg://p2v2:p2v2@127.0.0.1:55432/p2v2"  # pragma: allowlist secret
    redis_url: str = "redis://127.0.0.1:56379/0"
    admin_token: str | None = None  # P2V2_ADMIN_TOKEN: metrics only, 32+ bytes; unset = 503 (fail closed)
    jwt_secret: str  # required: no default, so a missing secret fails at startup
    reference_date: date | None = None
    anthropic_model: str = "claude-haiku-5-5"
    llm_mode: Literal["offline", "live"] = "offline"
    spend_cap_usd: float = 1.0
    # P2V2_LIVE_SPEND_FILE: the live chat's spend meter. The api image points it at a compose volume, so the cap
    # survives container recreation (the default resolves inside .venv in the installed image).
    live_spend_file: Path = REPO_ROOT / "data" / "v2_chat_live_spend.json"
    # P2V2_SPEND_LEDGER_FILE / P2V2_SPEND_REPORT_FILE: the cumulative ledger of every paid run (support_v2.spend).
    spend_ledger_file: Path = REPO_ROOT / "data" / "spend" / "ledger.json"
    spend_report_file: Path = REPO_ROOT / "SPEND.md"
    rpm_limit: int = 20
    token_budget: int = 30000
    turn_deadline_s: float = 60.0  # P2V2_TURN_DEADLINE_S: whole model/tool loop of one chat turn
    # P2V2_LEARNED_GUARD (ON by default): the learned injection layer after the rules, Wolf Defender small
    # (agent/wolf_guard.py), OR'ed with the rules. PROTOCOL DEVIATION: it failed its pre-registered selection bar
    # (262/298 = 0.879 against 0.90) and ships ON by a decision made after that (docs/v2/eval/guard_v3_ship_decision.md;
    # final sets: docs/v2/eval/guard_v3_final.md). The model files (about 600 MB, not in git) are read from
    # P2V2_GUARD_MODEL_DIR (default <P2V2_DATASETS_DIR or G:/datasets/p2>/_models/wolf_defender_small) and checked
    # against pinned sha256 at startup: a missing or changed file stops the app; it never runs rules only. The turn's
    # deadline clock starts before this layer, so its time counts inside P2V2_TURN_DEADLINE_S; its call times out
    # after P2V2_LEARNED_GUARD_TIMEOUT_S or at the turn deadline, whichever comes first. A timeout or error refuses
    # the turn (fail closed).
    # Modes: on (default; "1"/"true" also mean on), off ("0"/"false"), replay (CI and E2E only: replays the recorded
    # real Wolf scores from backend/evals/wolf_guard_scores.json; an unseen text is refused, never scored 0).
    learned_guard: Literal["on", "off", "replay"] = "on"
    guard_model_dir: Path | None = None
    # P2V2_GUARD_VERIFY_CACHE: a JSON file (a volume in compose) that remembers which model files matched their pinned
    # sha256, keyed on path + size + mtime, so a restart does not re-hash 563 MB. Unset = hash every start.
    guard_verify_cache: Path | None = None
    learned_guard_timeout_s: float = 5.0
    # P2V2_WOLF_JUDGE_BAND_CUT: Wolf's judge band (agent/graph.py, DECISIONS.md 2026-12-09). UNSET (the default) = no
    # band: every Wolf flag refuses. Set = a Wolf flag whose flagged scores are all below this cut, on a text the rules
    # passed, goes to the LLM judge for a second opinion (a judge failure keeps Wolf's refusal); at or above it Wolf
    # refuses. Must be above Wolf's threshold (0.5); a value above 1 sends every Wolf flag to the judge. Turning it on
    # is a security change: it needs the pre-registered addendum result (docs/v2/eval/judge_protocol_wolf_flagged.md)
    # AND John's OK.
    wolf_judge_band_cut: float | None = Field(default=None, gt=0.5, allow_inf_nan=False)
    # P2V2_LLM_JUDGE: the second-stage LLM injection judge (agent/llm_judge.py), after the rules and Wolf, only when
    # both passed. Unset = "off" with P2V2_LLM_MODE=offline and "on" with live; start-up refuses live with the judge
    # off unless P2V2_LLM_JUDGE_OFF_ALLOWED=1. "replay" (recorded verdicts; an unseen text refuses the turn) needs
    # P2V2_DEMO=1 or P2V2_BENCHMARK=1. Every call goes through the spend ledger ("live-judge", capped at
    # P2V2_JUDGE_SPEND_CAP_USD) and the session token budget; any failure refuses the turn (fail closed).
    llm_judge: Literal["on", "off", "replay"] | None = None
    llm_judge_off_allowed: bool = False
    judge_model: str = "claude-haiku-5-5"
    judge_spend_cap_usd: float = 0.50
    judge_timeout_s: float = 8.0
    # The judge's own per-session token budget (key `{prefix}:budget:judge:{session_id}`), apart from P2V2_TOKEN_BUDGET:
    # a judge refusal fails that turn closed and never latches the chat budget (judge fix round 1, controller ruling).
    judge_token_budget: int = Field(default=100000, gt=0)  # 30 turns need about 75k
    judge_max_concurrency: int = Field(default=4, gt=0)  # judge calls in flight at once, per process
    # ... and per session (at most 3: a few sessions must not hold every process slot; re-review m3)
    judge_session_max_concurrency: int = Field(default=2, gt=0, le=3)
    judge_replay_file: Path = REPO_ROOT / "backend" / "evals" / "llm_judge_replay.json"
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str | None = None
    v1_fixtures_dir: Path = REPO_ROOT / "fixtures"
    demo_login: bool = False  # P2V2_DEMO_LOGIN=1: POST /api/v1/sessions/demo issues JWTs for synthetic customers
    whatsapp_app_secret: str | None = None  # P2V2_WHATSAPP_APP_SECRET; unset = the webhook answers 503 (fail closed)
    # The approval outbox (read by GET /api/v1/admin/outbox) holds notices with the token's SHA-256 only. The plaintext
    # token goes to the approver channel alone: the SIMULATED approver mailbox (default <outbox>/mailbox), which no
    # HTTP endpoint serves (SA-03).
    approval_outbox_dir: Path = REPO_ROOT / "data" / "approval_outbox"
    approver_mailbox_dir: Path | None = None
    # Approvers sign in with their own signed token (core/approver_auth.py): HS256 with this key, audience
    # "p2v2-approver", subject = approver id. Only ids listed in P2V2_APPROVER_IDS (comma-separated) are accepted, so
    # removing an id revokes its tokens. Unset key = approvals and admin endpoints answer 503 (fail closed).
    approver_signing_key: str | None = None
    approver_ids: str = ""
    # Startup safety (core/startup_safety.py). P2V2_DEMO=1: local demo (published dev secrets, frozen date, demo
    # login allowed), only on loopback. P2V2_LISTEN_HOST: where the api is reachable (uvicorn --host, or for a container
    # the host side of the published port); unset or not loopback = a public host, whatever P2V2_PUBLIC_DEPLOY says.
    # P2V2_BENCHMARK=1: offline benchmark runs (frozen business date), never on a public host.
    demo: bool = False
    benchmark: bool = False
    listen_host: str | None = None
    demo_live_allowed: bool = False  # SA-20: live model plus demo login only when explicitly allowed
    # WebSocket limits (SA-07): auth within N s, connection caps per client address and per process, frame size in
    # UTF-8 bytes, chat frames per session socket per minute. Per-session turn rate in the graph (session_rpm_limit).
    ws_auth_timeout_s: float = 5.0
    ws_max_connections_per_address: int = 20
    ws_max_connections: int = 500
    ws_max_frame_bytes: int = 16 * 1024
    ws_frames_per_minute: int = 30
    session_rpm_limit: int = 20
    demo_rpm_per_address: int = 10  # SA-20: demo logins + WhatsApp simulator per client address per minute
    # P2V2_PUBLIC_DEPLOY=1: the host is reachable by others. Start-up then refuses the demo login, the published
    # placeholder JWT secrets, and an admin token or WhatsApp app secret shorter than 32 bytes.
    public_deploy: bool = False

    @field_validator("learned_guard", "llm_judge", mode="before")
    @classmethod
    def _guard_mode(cls, value: object) -> object:
        """Booleans and the old "1"/"0" values keep working: true -> on, false -> off."""
        if isinstance(value, bool):
            return "on" if value else "off"
        if isinstance(value, str) and value.strip().lower() in _TRUE:
            return "on"
        if isinstance(value, str) and value.strip().lower() in _FALSE:
            return "off"
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("jwt_secret")
    @classmethod
    def _secret_long_enough(cls, value: str) -> str:
        # Never echo the value: the error names only the length.
        if len(value.encode()) < MIN_SECRET_BYTES:
            raise ValueError(
                f"P2V2_JWT_SECRET must be at least {MIN_SECRET_BYTES} bytes (got {len(value.encode())}); "
                'make one with: python -c "import secrets; print(secrets.token_hex(32))"'
            )
        return value

    @model_validator(mode="after")
    def _safe_for_a_public_host(self) -> "Settings":
        if not self.public_deploy:
            return self
        if self.demo_login:
            raise ValueError("P2V2_PUBLIC_DEPLOY=1 refuses P2V2_DEMO_LOGIN=1 (it issues tokens for any demo customer)")
        if self.jwt_secret in PUBLISHED_JWT_PLACEHOLDERS:
            raise ValueError("P2V2_PUBLIC_DEPLOY=1 refuses a published placeholder P2V2_JWT_SECRET: set a random one")
        secrets = (("P2V2_ADMIN_TOKEN", self.admin_token), ("P2V2_WHATSAPP_APP_SECRET", self.whatsapp_app_secret))
        for name, value in secrets:
            if value is not None and len(value.encode()) < MIN_SECRET_BYTES:
                raise ValueError(f"{name} must be at least {MIN_SECRET_BYTES} bytes when P2V2_PUBLIC_DEPLOY=1")
        return self

    def mailbox_dir(self) -> Path:
        """The simulated approver mailbox (plaintext tokens): never inside a directory an endpoint serves as a list."""
        return self.approver_mailbox_dir or self.approval_outbox_dir / "mailbox"

    def approver_id_set(self) -> frozenset[str]:
        return frozenset(i.strip() for i in self.approver_ids.split(",") if i.strip())

    def guard_model_path(self) -> Path:
        """Where the Wolf model files are: P2V2_GUARD_MODEL_DIR, else under the dataset root."""
        if self.guard_model_dir is not None:
            return self.guard_model_dir
        from support_v2.agent.wolf_guard import FOLDER
        from support_v2.datasets.paths import data_root

        return data_root() / "_models" / FOLDER

    def judge_mode(self) -> Literal["on", "off", "replay"]:
        """P2V2_LLM_JUDGE, or its default for the model mode: off offline, on live."""
        if self.llm_judge is not None:
            return self.llm_judge
        return "on" if self.llm_mode == "live" else "off"

    def judge_effective_timeout_s(self) -> float:
        return min(self.judge_timeout_s, self.turn_deadline_s)

    def learned_guard_effective_timeout_s(self) -> float:
        return min(self.learned_guard_timeout_s, self.turn_deadline_s)

    def anthropic_api_key(self) -> str:
        """Return the API key for live mode; raise a clear error if it is missing.

        Checked at use time (not at startup) so offline runs never need a key.
        """
        key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if self.llm_mode == "live" and not key:
            raise MissingApiKeyError(
                "P2V2_LLM_MODE=live needs ANTHROPIC_API_KEY in the environment. "
                "Set it in the environment (docker compose reads .env), or use P2V2_LLM_MODE=offline."
            )
        return key


def load_settings() -> Settings:
    # jwt_secret (required) comes from the environment; passing no keyword arguments keeps mypy from treating it as
    # a missing constructor argument, with or without its incremental cache.
    from_env: dict[str, Any] = {}
    return Settings(**from_env)
