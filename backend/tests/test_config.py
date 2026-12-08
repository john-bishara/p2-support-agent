from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from support_v2.core.config import REPO_ROOT, MissingApiKeyError, load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("P2V2_CACHE_COSINE", "P2V2_LLM_MODE", "P2V2_REFERENCE_DATE", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    # >= 32 bytes: Settings refuses shorter HS256 secrets (Task 10).
    monkeypatch.setenv("P2V2_JWT_SECRET", "test-secret-" + "x" * 24)  # pragma: allowlist secret
    for name in ("P2V2_DEMO_LOGIN", "P2V2_WHATSAPP_APP_SECRET", "P2V2_APPROVAL_OUTBOX_DIR"):
        monkeypatch.delenv(name, raising=False)


def test_defaults() -> None:
    s = load_settings()
    assert s.cache_cosine == 0.94
    assert s.rpm_limit == 20
    assert s.token_budget == 30000
    assert s.llm_mode == "offline"
    assert s.anthropic_model == "claude-haiku-5-5"
    assert s.spend_cap_usd == 1.0
    assert s.reference_date is None
    assert s.v1_fixtures_dir.name == "fixtures"


def test_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("P2V2_CACHE_COSINE", "0.9")
    monkeypatch.setenv("P2V2_REFERENCE_DATE", "2026-12-01")
    s = load_settings()
    assert s.cache_cosine == 0.9
    assert s.reference_date == date(2026, 12, 1)


def test_jwt_secret_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("P2V2_JWT_SECRET")
    with pytest.raises(ValidationError):
        load_settings()


def test_live_mode_without_key_fails_at_use_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("P2V2_LLM_MODE", "live")
    s = load_settings()  # loading is fine
    with pytest.raises(MissingApiKeyError, match="ANTHROPIC_API_KEY"):
        s.anthropic_api_key()


def test_live_mode_with_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("P2V2_LLM_MODE", "live")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert load_settings().anthropic_api_key() == "sk-test"


def test_dev_default_fixtures_dir_exists() -> None:
    d = load_settings().v1_fixtures_dir
    assert d.is_dir()
    assert (d / "orders.json").is_file()


def test_short_jwt_secret_is_refused_with_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("P2V2_JWT_SECRET", "x" * 31)  # pragma: allowlist secret
    with pytest.raises(ValidationError, match="at least 32 bytes") as caught:
        load_settings()
    assert "x" * 31 not in str(caught.value)  # the value itself is never echoed
    monkeypatch.setenv("P2V2_JWT_SECRET", "x" * 32)  # pragma: allowlist secret
    assert len(load_settings().jwt_secret) == 32


def test_channel_settings_default_closed() -> None:
    s = load_settings()
    assert s.demo_login is False  # demo login endpoint answers 404 unless P2V2_DEMO_LOGIN=1
    assert s.whatsapp_app_secret is None  # webhook answers 503 unless set
    assert s.approval_outbox_dir.name == "approval_outbox"


def test_compose_dev_jwt_default_is_long_enough() -> None:
    import re

    from support_v2.core.config import REPO_ROOT
    from support_v2.core.jwt_auth import MIN_SECRET_BYTES

    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    defaults = re.findall(r"P2V2_JWT_SECRET:-([^}]+)}", compose)
    assert defaults and all(len(d.encode()) >= MIN_SECRET_BYTES for d in defaults)
    example = (REPO_ROOT / ".env.example").read_bytes().decode("utf-8")
    placeholder = re.search(r"^P2V2_JWT_SECRET=(\S*)", example, re.M)
    assert placeholder and len(placeholder.group(1).encode()) >= MIN_SECRET_BYTES


def test_live_spend_file_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("P2V2_LIVE_SPEND_FILE", str(tmp_path / "spend.json"))
    assert load_settings().live_spend_file == tmp_path / "spend.json"


def test_api_image_keeps_live_spend_in_a_compose_volume() -> None:
    """The $1 live cap must survive container recreation, and the container must write the repo's own ledger
    (one cumulative total and lifetime cap; review I2): the repo's data/spend is bind-mounted."""
    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "P2V2_LIVE_SPEND_FILE=/repo/data/spend/v2_chat_live_spend.json" in dockerfile
    assert "P2V2_SPEND_LEDGER_FILE=/repo/data/spend/ledger.json" in dockerfile  # the ledger shares the volume
    assert "./data/spend:/repo/data/spend" in compose and "./SPEND.md:/repo/SPEND.md" in compose
    assert "P2V2_SPEND_REPORT_FILE=/repo/SPEND.md" in dockerfile
