import os
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from support_v2.core.config import REPO_ROOT, MissingApiKeyError, Settings, load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("P2V2_RPM_LIMIT", "P2V2_LLM_MODE", "P2V2_REFERENCE_DATE", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    # >= 32 bytes: Settings refuses shorter HS256 secrets (Task 10).
    monkeypatch.setenv("P2V2_JWT_SECRET", "test-secret-" + "x" * 24)  # pragma: allowlist secret
    channel = ("P2V2_DEMO_LOGIN", "P2V2_WHATSAPP_APP_SECRET", "P2V2_APPROVAL_OUTBOX_DIR")
    for name in (*channel, "P2V2_PUBLIC_DEPLOY", "P2V2_ADMIN_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def test_defaults() -> None:
    s = load_settings()
    assert not hasattr(s, "cache_cosine")  # the semantic cache tier was removed (2026-12-08)
    assert s.rpm_limit == 20
    assert s.token_budget == 30000
    assert s.llm_mode == "offline"
    assert s.anthropic_model == "claude-haiku-5-5"
    assert s.spend_cap_usd == 1.0
    assert s.reference_date is None
    assert s.v1_fixtures_dir.name == "fixtures"


def test_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("P2V2_RPM_LIMIT", "7")
    monkeypatch.setenv("P2V2_REFERENCE_DATE", "2026-12-01")
    s = load_settings()
    assert s.rpm_limit == 7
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


# --- P2V2_PUBLIC_DEPLOY (limitations sweep 2026-12-08; T10 M6/M7, final-review m10) --------------------------------
STRONG = "s" * 40  # pragma: allowlist secret


def _public(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    monkeypatch.setenv("P2V2_PUBLIC_DEPLOY", "1")
    monkeypatch.setenv("P2V2_JWT_SECRET", STRONG)
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def test_public_deploy_defaults_off_and_starts_with_safe_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_settings().public_deploy is False
    _public(monkeypatch, P2V2_ADMIN_TOKEN="a" * 32, P2V2_WHATSAPP_APP_SECRET="w" * 32)
    assert load_settings().public_deploy is True


def test_public_deploy_refuses_demo_login(monkeypatch: pytest.MonkeyPatch) -> None:
    _public(monkeypatch, P2V2_DEMO_LOGIN="1")
    with pytest.raises(ValidationError, match="P2V2_DEMO_LOGIN"):
        load_settings()


def test_public_deploy_refuses_the_published_placeholder_jwt_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    import re

    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    example = (REPO_ROOT / ".env.example").read_bytes().decode("utf-8")
    published = re.findall(r"P2V2_JWT_SECRET:-([^}]+)}", compose) + re.findall(r"^P2V2_JWT_SECRET=(\S+)", example, re.M)
    assert len(published) == 2
    for value in published:
        _public(monkeypatch, P2V2_JWT_SECRET=value)
        with pytest.raises(ValidationError, match="published placeholder") as caught:
            load_settings()
        assert value not in str(caught.value)


@pytest.mark.parametrize("name", ["P2V2_ADMIN_TOKEN", "P2V2_WHATSAPP_APP_SECRET"])
def test_public_deploy_refuses_short_admin_and_webhook_secrets(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    _public(monkeypatch, **{name: "short-secret"})
    with pytest.raises(ValidationError, match=f"{name} must be at least 32 bytes") as caught:
        load_settings()
    assert "short-secret" not in str(caught.value)


def test_compose_passes_public_deploy_through() -> None:
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "P2V2_PUBLIC_DEPLOY: ${P2V2_PUBLIC_DEPLOY:-0}" in compose
    assert b"P2V2_PUBLIC_DEPLOY=0\r\n" in (REPO_ROOT / ".env.example").read_bytes()


def test_compose_redis_keeps_budgets_and_latches_across_recreation() -> None:
    """Token budgets, budget latches, session owners and throttle windows live in Redis: a recreated container must
    not hand every session a fresh budget (final-review m5). AOF on a named volume."""
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    redis_block = compose.split("\n  redis:\n", 1)[1].split("\n  api:\n", 1)[0]
    assert "command: redis-server --appendonly yes " in redis_block
    assert "- redis_data:/data" in redis_block
    assert "\n  redis_data:\n" in compose.split("\nvolumes:\n", 1)[1] + "\n"


def test_compose_redis_password_reaches_server_healthcheck_and_api() -> None:
    """SA-05: P2V2_REDIS_PASSWORD turns on requirepass, and the healthcheck and the api's URL use the same value."""
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    redis_block = compose.split("\n  redis:\n", 1)[1].split("\n  api:\n", 1)[0]
    assert '${P2V2_REDIS_PASSWORD:+--requirepass "$P2V2_REDIS_PASSWORD"}' in redis_block
    assert '${P2V2_REDIS_PASSWORD:+-a \\"$P2V2_REDIS_PASSWORD\\" --no-auth-warning}' in redis_block
    assert "P2V2_REDIS_URL: redis://${P2V2_REDIS_PASSWORD:+:$P2V2_REDIS_PASSWORD@}redis:6379/0" in compose


def test_compose_is_safe_by_default() -> None:
    """SA-04: demo mode and demo login are off unless the operator turns them on, and the listen host is unset
    (counted as public, so every public-host check runs)."""
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "P2V2_DEMO: ${P2V2_DEMO:-0}" in compose
    assert "P2V2_DEMO_LOGIN: ${P2V2_DEMO_LOGIN:-0}" in compose
    assert "P2V2_LISTEN_HOST: ${P2V2_LISTEN_HOST:-}" in compose
    assert "P2V2_REFERENCE_DATE: ${P2V2_REFERENCE_DATE:-}" in compose  # a frozen date is refused outside the demo


def test_compose_forwards_the_documented_settings_and_bounds_resources(monkeypatch: pytest.MonkeyPatch) -> None:
    """Final review O-I1/O-I4: a setting documented in .env.example must reach the api container, an empty value
    must mean unset, and the long-running services restart and have memory/pid limits."""
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    env = services["api"]["environment"]
    for name in ("P2V2_WOLF_JUDGE_BAND_CUT", "P2V2_DEMO_LIVE_ALLOWED", "P2V2_BENCHMARK", "P2V2_SESSION_RPM_LIMIT",
                 "P2V2_WS_AUTH_TIMEOUT_S", "P2V2_WS_MAX_CONNECTIONS_PER_ADDRESS", "P2V2_WS_MAX_CONNECTIONS",
                 "P2V2_WS_MAX_FRAME_BYTES", "P2V2_WS_FRAMES_PER_MINUTE"):
        assert env[name].startswith("${" + name + ":-"), name
        assert name.removeprefix("P2V2_").lower() in Settings.model_fields, name
    # The unset (empty) form of every new key must parse to the safe default.
    for name in ("P2V2_WOLF_JUDGE_BAND_CUT", "P2V2_DEMO_LIVE_ALLOWED", "P2V2_BENCHMARK"):
        monkeypatch.setenv(name, "")
    settings = Settings(jwt_secret="x" * 32)
    assert settings.wolf_judge_band_cut is None and not settings.demo_live_allowed and not settings.benchmark
    assert env["P2V2_WOLF_JUDGE_BAND_CUT"] == "${P2V2_WOLF_JUDGE_BAND_CUT:-}"
    assert env["P2V2_DEMO_LIVE_ALLOWED"] == "${P2V2_DEMO_LIVE_ALLOWED:-0}"
    assert env["P2V2_BENCHMARK"] == "${P2V2_BENCHMARK:-0}"
    for service in ("postgres", "redis", "api", "frontend"):
        block = services[service]
        assert block["restart"] == "unless-stopped", service  # on-failure misses a clean reboot (exit 0)
        assert block["mem_limit"] and block["pids_limit"], service
    assert services["api"]["stop_grace_period"] == "30s"
    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "--timeout-graceful-shutdown 20" in dockerfile  # below the 30 s stop_grace_period


def test_env_example_documents_benchmark_and_demo_live_allowed() -> None:
    example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "# P2V2_BENCHMARK=0" in example and "# P2V2_DEMO_LIVE_ALLOWED=0" in example


def test_v2_ci_pins_actions_by_commit_and_validates_compose() -> None:
    """A moved tag cannot change what CI runs (T11 M13), and a broken docker-compose.yml fails CI (final m7)."""
    ci = (REPO_ROOT / ".github" / "workflows" / "ci-v2.yml").read_text(encoding="utf-8")
    uses = [line.split("uses:", 1)[1].strip() for line in ci.splitlines() if "uses:" in line]
    assert uses and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}  # v\d+", u) for u in uses), uses
    assert "docker compose -f docker-compose.yml config -q" in ci


def test_the_api_sees_the_client_address_behind_the_frontend_proxy() -> None:
    """`/api/v1/sessions/refresh` is reached through nginx (5182) and throttled per client address: without this the
    api would see nginx's address for every browser. nginx OVERWRITES X-Forwarded-For with the peer address (a client
    cannot inject one), and uvicorn trusts it ONLY from nginx's fixed address on the `proxy` network, so a direct
    caller on 8022 cannot set its own address (sweep fix round 1, review I1; the behaviour is tested in
    test_auth_throttle.py with uvicorn's middleware)."""
    nginx = (REPO_ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert nginx.count("proxy_set_header X-Forwarded-For $remote_addr;") == 2  # /api/ and /ws/
    assert "$proxy_add_x_forwarded_for" not in nginx
    assert "include /etc/nginx/snippets/real-ip.conf;" in nginx
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert services["api"]["environment"]["FORWARDED_ALLOW_IPS"] == "${P2V2_FORWARDED_ALLOW_IPS:-10.222.22.10}"
    assert services["frontend"]["networks"] == {"proxy": {"ipv4_address": "10.222.22.10"}}  # proxy network only
    assert set(services["api"]["networks"]) == {"default", "proxy"}
    assert compose["networks"]["proxy"]["ipam"]["config"] == [{"subnet": "10.222.22.0/24"}]
    assert services["frontend"]["environment"]["P2V2_NGINX_REAL_IP_FROM"] == "${P2V2_NGINX_REAL_IP_FROM:-}"
    dockerfile = (REPO_ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY --chmod=755 docker/40-real-ip.sh /docker-entrypoint.d/40-real-ip.sh" in dockerfile


def _real_ip(tmp_path: Path, value: str | None) -> tuple[int, str]:
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("no POSIX sh on this machine")
    out = tmp_path / "real-ip.conf"
    env = {**os.environ, "REAL_IP_SNIPPET": out.as_posix()}
    env.pop("P2V2_NGINX_REAL_IP_FROM", None)
    if value is not None:
        env["P2V2_NGINX_REAL_IP_FROM"] = value
    script = (REPO_ROOT / "frontend" / "docker" / "40-real-ip.sh").as_posix()
    done = subprocess.run([sh, script], env=env, capture_output=True, text=True, timeout=10, check=False)
    return done.returncode, out.read_text(encoding="utf-8") if out.exists() else ""


@pytest.mark.parametrize("value", [None, ""])
def test_nginx_trusts_no_forwarded_header_unless_an_outer_proxy_is_named(tmp_path: Path, value: str | None) -> None:
    assert _real_ip(tmp_path, value) == (0, "")


def test_nginx_takes_the_client_from_a_named_outer_proxy(tmp_path: Path) -> None:
    """I2: behind a load balancer, nginx's real_ip makes $remote_addr the client, so the windows are per client."""
    code, snippet = _real_ip(tmp_path, "10.0.0.5,2001:db8::/32")
    assert code == 0
    assert snippet == (
        "set_real_ip_from 10.0.0.5;\nset_real_ip_from 2001:db8::/32;\n"
        "real_ip_header X-Forwarded-For;\nreal_ip_recursive on;\n"
    )


@pytest.mark.parametrize(
    "value",
    # the last four would trust every client's X-Forwarded-For (fix round 2, A-M5)
    ["10.0.0.5;evil", "lb.example.test", "10.0.0.5 all", "0.0.0.0/0", "::/0", "10.0.0.5,0.0.0.0/00", "10.0.0.0/"],
)
def test_a_malformed_outer_proxy_value_stops_nginx(tmp_path: Path, value: str) -> None:
    code, _ = _real_ip(tmp_path, value)
    assert code != 0
