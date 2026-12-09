"""SA-04, SA-05, SA-16, SA-20, SA-23: the api refuses to start with unsafe defaults.

Rules (core/startup_safety.py):
- outside demo mode (P2V2_DEMO unset), any published or default secret stops the start: the published JWT
  placeholders, the dev database password, a Redis URL without a password on a non-loopback host;
- P2V2_DEMO=1 is allowed only on loopback (P2V2_LISTEN_HOST); demo login needs P2V2_DEMO=1;
- a host that is not loopback is a public deploy automatically: demo, demo login, short secrets, a frozen business
  date, a Redis URL without credentials and the dev DB password are refused, and the OpenAPI docs are off;
- a frozen business date (P2V2_REFERENCE_DATE) applies only in demo or benchmark mode.
"""

import logging
from datetime import date
from typing import Any

import pytest

from support_v2.core.config import PUBLISHED_JWT_PLACEHOLDERS, Settings
from support_v2.core.startup_safety import UnsafeStartup, assert_safe_to_start, is_public

STRONG = "s" * 40  # pragma: allowlist secret
PROD_DB = "postgresql+asyncpg://app:" + "p" * 24 + "@db.internal:5432/p2v2"  # pragma: allowlist secret
PROD_REDIS = "rediss://:" + "r" * 24 + "@cache.internal:6380/0"  # pragma: allowlist secret


def _prod(**kw: Any) -> Settings:
    values: dict[str, Any] = {
        "jwt_secret": STRONG,
        "database_url": PROD_DB,
        "redis_url": PROD_REDIS,
        "listen_host": "0.0.0.0",
        "approver_signing_key": "k" * 40,  # pragma: allowlist secret
    }
    return Settings(**(values | kw))


def _demo(**kw: Any) -> Settings:
    values: dict[str, Any] = {"jwt_secret": STRONG, "demo": True, "listen_host": "127.0.0.1"}
    return Settings(**(values | kw))


def test_a_production_configuration_starts() -> None:
    assert_safe_to_start(_prod())


def test_the_listen_host_defaults_to_public() -> None:
    assert is_public(Settings(jwt_secret=STRONG)) is True  # unknown host: treated as reachable by others
    assert is_public(_demo()) is False
    for host in ("127.0.0.1", "::1", "localhost", "127.0.0.5"):
        assert is_public(_demo(listen_host=host)) is False
    assert is_public(_demo(listen_host="0.0.0.0")) is True
    assert is_public(_demo(listen_host="127.0.0.1", public_deploy=True)) is True


@pytest.mark.parametrize("secret", sorted(PUBLISHED_JWT_PLACEHOLDERS))
def test_published_jwt_secret_is_refused_outside_demo_mode(secret: str) -> None:
    with pytest.raises(UnsafeStartup, match="P2V2_JWT_SECRET") as caught:
        assert_safe_to_start(_prod(jwt_secret=secret, listen_host="127.0.0.1"))
    assert secret not in str(caught.value)
    assert_safe_to_start(_demo(jwt_secret=secret))  # demo on loopback: allowed


def test_dev_database_password_is_refused_outside_demo_mode() -> None:
    with pytest.raises(UnsafeStartup, match="database password"):
        assert_safe_to_start(_prod(database_url=Settings.model_fields["database_url"].default, listen_host="::1"))
    assert_safe_to_start(_demo())


def test_demo_mode_only_on_loopback() -> None:
    with pytest.raises(UnsafeStartup, match="P2V2_DEMO=1"):
        assert_safe_to_start(_demo(listen_host="0.0.0.0"))
    with pytest.raises(UnsafeStartup, match="P2V2_DEMO=1"):
        assert_safe_to_start(_demo(listen_host=None))


def test_demo_login_needs_demo_mode() -> None:
    with pytest.raises(UnsafeStartup, match="P2V2_DEMO_LOGIN"):
        assert_safe_to_start(_prod(demo_login=True, listen_host="127.0.0.1"))
    assert_safe_to_start(_demo(demo_login=True))


def test_a_public_host_refuses_short_secrets_and_redis_without_a_password() -> None:
    with pytest.raises(UnsafeStartup, match="P2V2_ADMIN_TOKEN"):
        assert_safe_to_start(_prod(admin_token="short"))
    with pytest.raises(UnsafeStartup, match="P2V2_WHATSAPP_APP_SECRET"):
        assert_safe_to_start(_prod(whatsapp_app_secret="short"))  # pragma: allowlist secret
    with pytest.raises(UnsafeStartup, match="P2V2_APPROVER_SIGNING_KEY"):
        assert_safe_to_start(_prod(approver_signing_key="short"))
    with pytest.raises(UnsafeStartup, match="Redis"):
        assert_safe_to_start(_prod(redis_url="redis://cache.internal:6379/0"))


def test_secret_values_never_appear_in_the_error() -> None:
    with pytest.raises(UnsafeStartup) as caught:
        assert_safe_to_start(_prod(admin_token="short-admin-value"))
    assert "short-admin-value" not in str(caught.value)


def test_frozen_business_date_only_in_demo_or_benchmark_mode() -> None:
    with pytest.raises(UnsafeStartup, match="P2V2_REFERENCE_DATE"):
        assert_safe_to_start(_prod(reference_date=date(2026, 12, 1)))
    with pytest.raises(UnsafeStartup, match="P2V2_REFERENCE_DATE"):
        assert_safe_to_start(_prod(reference_date=date(2026, 12, 1), listen_host="127.0.0.1"))
    assert_safe_to_start(_demo(reference_date=date(2026, 12, 1)))
    assert_safe_to_start(_prod(reference_date=date(2026, 12, 1), listen_host="127.0.0.1", benchmark=True))


def test_benchmark_mode_is_refused_on_a_public_host() -> None:
    with pytest.raises(UnsafeStartup, match="P2V2_BENCHMARK"):
        assert_safe_to_start(_prod(benchmark=True))


def test_live_model_with_demo_login_needs_an_explicit_allow() -> None:
    """SA-20: live mode plus demo login lets anyone spend the cap; refused unless P2V2_DEMO_LIVE_ALLOWED=1."""
    with pytest.raises(UnsafeStartup, match="P2V2_LLM_MODE=live"):
        assert_safe_to_start(_demo(demo_login=True, llm_mode="live"))
    assert_safe_to_start(_demo(demo_login=True, llm_mode="live", demo_live_allowed=True))


def test_create_app_refuses_an_unsafe_configuration() -> None:
    from support_v2.app import create_app

    with pytest.raises(UnsafeStartup):
        create_app(_prod(jwt_secret=sorted(PUBLISHED_JWT_PLACEHOLDERS)[0], listen_host="127.0.0.1"))


def test_openapi_docs_are_off_on_a_public_host() -> None:
    """SA-16: the schema hands out the admin surface; served only on loopback."""
    from support_v2.app import create_app

    public = create_app(_prod())
    assert public.openapi_url is None and public.docs_url is None and public.redoc_url is None
    local = create_app(_demo())
    assert local.openapi_url is not None


def test_replay_guard_mode_is_refused_outside_demo_and_benchmark() -> None:
    """Replay mode answers only recorded texts (CI and E2E): not the shipped guard, so a real deploy refuses it."""
    with pytest.raises(UnsafeStartup, match="P2V2_LEARNED_GUARD=replay"):
        assert_safe_to_start(_prod(learned_guard="replay"))
    assert_safe_to_start(_demo(learned_guard="replay"))


def test_compose_empty_values_count_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """docker-compose passes `${VAR:-}` as an empty string. Empty must mean unset (fail-closed defaults), never a
    0-byte secret or an empty listen host that the checks would read differently."""
    monkeypatch.setenv("P2V2_JWT_SECRET", STRONG)
    for name in ("P2V2_APPROVER_SIGNING_KEY", "P2V2_ADMIN_TOKEN", "P2V2_WHATSAPP_APP_SECRET", "P2V2_LISTEN_HOST"):
        monkeypatch.setenv(name, "")
    settings = Settings()
    assert settings.approver_signing_key is None
    assert settings.admin_token is None
    assert settings.whatsapp_app_secret is None
    assert settings.listen_host is None
    assert is_public(settings)


# --- hardening fix round 1 (review #5, #9) ------------------------------------------------------------------------
@pytest.mark.parametrize(
    "name",
    ["admin_token", "approver_signing_key", "whatsapp_app_secret"],  # pragma: allowlist secret
)
@pytest.mark.parametrize("where", ["loopback", "demo"])
def test_a_short_secret_is_refused_on_every_host_once_it_is_set(name: str, where: str) -> None:
    """Review #5/#9: the ops bearer is guessable online if it is short, and a short approver key made every approver
    call a 500. Each is refused at start-up wherever it is set, loopback and demo included."""
    short = "ops-" + "x" * 20  # 24 bytes: a realistic hand-typed token that is still too short
    config = _demo(**{name: short}) if where == "demo" else _prod(listen_host="127.0.0.1", **{name: short})
    with pytest.raises(UnsafeStartup, match=f"P2V2_{name.upper()} must be at least 32 bytes") as caught:
        assert_safe_to_start(config)
    assert short not in str(caught.value)


def test_a_long_secret_or_none_is_accepted_on_loopback() -> None:
    assert_safe_to_start(_prod(listen_host="127.0.0.1", admin_token=None))
    assert_safe_to_start(_demo(admin_token="o" * 32, whatsapp_app_secret="w" * 32, approver_signing_key="k" * 32))


def test_the_learned_guard_off_on_a_public_host_is_logged_as_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    """Review #14: rules-only screening is allowed (the side-effect controls stand on their own), but never silently
    on a host that others can reach."""
    with caplog.at_level(logging.WARNING, logger="support_v2.startup"):
        assert_safe_to_start(_prod(learned_guard="off"))
    assert "P2V2_LEARNED_GUARD=0 on a public host" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="support_v2.startup"):
        assert_safe_to_start(_prod(learned_guard="on"))
        assert_safe_to_start(_prod(listen_host="127.0.0.1", learned_guard="off"))
    assert "P2V2_LEARNED_GUARD" not in caplog.text


# ---- the LLM injection judge (P2V2_LLM_JUDGE) ------------------------------------------------------------------
def test_live_mode_runs_the_judge_by_default() -> None:
    assert _prod(llm_mode="live").judge_mode() == "on"
    assert_safe_to_start(_prod(llm_mode="live"))


def test_live_mode_with_the_judge_off_is_refused_unless_allowed() -> None:
    with pytest.raises(UnsafeStartup, match="P2V2_LLM_JUDGE_OFF_ALLOWED"):
        assert_safe_to_start(_prod(llm_mode="live", llm_judge="off"))
    assert_safe_to_start(_prod(llm_mode="live", llm_judge="off", llm_judge_off_allowed=True))


def test_offline_mode_may_run_without_the_judge() -> None:
    assert _prod().judge_mode() == "off"
    assert_safe_to_start(_prod())


def test_judge_replay_needs_demo_or_benchmark_mode() -> None:
    with pytest.raises(UnsafeStartup, match="P2V2_LLM_JUDGE=replay"):
        assert_safe_to_start(_prod(llm_judge="replay"))
    assert_safe_to_start(_demo(llm_judge="replay"))
    assert_safe_to_start(_prod(llm_judge="replay", benchmark=True, listen_host="127.0.0.1"))


def test_the_e2e_launcher_forces_the_judge_off() -> None:
    from support_v2.core.config import REPO_ROOT

    launcher = (REPO_ROOT / "frontend" / "e2e" / "ci" / "serve_api.py").read_text(encoding="utf-8")
    assert 'os.environ["P2V2_LLM_JUDGE"] = "off"' in launcher
    assert "P2V2_LLM_MODE" not in launcher  # offline: so the judge being off is allowed at start-up


def test_an_offline_demo_with_the_judge_on_needs_the_demo_live_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    # Judge review I7: the judge's calls are paid and send masked text to Anthropic, like the live model.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")  # pragma: allowlist secret
    with pytest.raises(UnsafeStartup, match="P2V2_DEMO_LIVE_ALLOWED"):
        assert_safe_to_start(_demo(demo_login=True, llm_judge="on"))
    assert_safe_to_start(_demo(demo_login=True, llm_judge="on", demo_live_allowed=True))
    assert_safe_to_start(_demo(demo_login=True))  # offline, judge off: nothing is paid



def test_an_offline_app_with_the_judge_on_and_no_key_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # Re-review m7: it would start, then refuse every turn.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(UnsafeStartup, match="ANTHROPIC_API_KEY"):
        assert_safe_to_start(_prod(llm_judge="on"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")  # pragma: allowlist secret
    assert_safe_to_start(_prod(llm_judge="on"))
