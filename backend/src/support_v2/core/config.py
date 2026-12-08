"""Settings for the v2 backend. All values come from P2V2_* environment variables."""

import os
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[4]


class MissingApiKeyError(RuntimeError):
    """Raised when live mode is used without an Anthropic API key."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="P2V2_", extra="ignore")

    database_url: str = "postgresql+asyncpg://p2v2:p2v2@127.0.0.1:55432/p2v2"  # pragma: allowlist secret
    redis_url: str = "redis://127.0.0.1:56379/0"
    admin_token: str | None = None  # P2V2_ADMIN_TOKEN; unset = approvals API answers 503 (fail closed)
    jwt_secret: str  # required: no default, so a missing secret fails at startup
    reference_date: date | None = None
    anthropic_model: str = "claude-haiku-5-5"
    llm_mode: Literal["offline", "live"] = "offline"
    spend_cap_usd: float = 1.0
    cache_cosine: float = 0.94
    rpm_limit: int = 20
    token_budget: int = 30000
    turn_deadline_s: float = 60.0  # P2V2_TURN_DEADLINE_S: whole model/tool loop of one chat turn
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str | None = None
    v1_fixtures_dir: Path = REPO_ROOT / "fixtures"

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
