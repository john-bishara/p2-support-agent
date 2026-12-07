from datetime import date

import pytest
from pydantic import ValidationError

from support_v2.core.config import MissingApiKeyError, load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("P2V2_CACHE_COSINE", "P2V2_LLM_MODE", "P2V2_REFERENCE_DATE", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("P2V2_JWT_SECRET", "test-secret")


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
