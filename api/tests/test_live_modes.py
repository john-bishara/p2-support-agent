"""Review finding 12 (live mode) and the claude-cli mode: mocked SDK and a fake subprocess, no network."""

from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from support_agent import grounding
from support_agent.config import PROJECT_ROOT, Settings
from support_agent.llm import AnthropicLLM, ClaudeCodeCLILLM, RecordedLLM, source_of
from support_agent.pipeline import Pipeline, _parse_intent

# ---------- fenced JSON ----------


@pytest.mark.parametrize("raw", [
    '```json\n{"reply": "Hallo [NAME].", "actions": []}\n```',
    '```\n{"reply": "Hallo [NAME].", "actions": []}\n```',
    '  ```JSON\n{"reply": "Hallo [NAME].", "actions": []}```  ',
])
def test_fenced_json_draft_is_parsed(raw: str) -> None:
    assert grounding.parse_draft(raw) == {"reply": "Hallo [NAME].", "actions": []}


def test_fenced_json_intent_is_parsed() -> None:
    assert _parse_intent('```json\n{"intent": "order_status"}\n```') == "order_status"


def test_prose_around_json_still_fails_closed() -> None:
    assert grounding.parse_draft('Sure! {"reply": "x", "actions": []}') is None


# ---------- AnthropicLLM with a mocked SDK ----------


class _FakeMessages:
    def __init__(self, behaviour: str) -> None:
        self.behaviour = behaviour
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.behaviour == "error":
            raise TimeoutError("simulated timeout")
        usage = types.SimpleNamespace(input_tokens=1000, output_tokens=200)
        content = [types.SimpleNamespace(text='{"intent": "order_status"}')]
        return types.SimpleNamespace(usage=usage, content=content, model="claude-haiku-5-5-20990101")


def _fake_anthropic(monkeypatch: pytest.MonkeyPatch, behaviour: str = "ok") -> dict[str, Any]:
    seen: dict[str, Any] = {}

    class Anthropic:
        def __init__(self, **kwargs: Any) -> None:
            seen["client_kwargs"] = kwargs
            self.messages = _FakeMessages(behaviour)
            seen["messages"] = self.messages

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=Anthropic))
    return seen


def _settings(tmp_path: Path, **kw: Any) -> Settings:
    return Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox", **kw)


def test_live_call_has_timeout_retries_and_per_answer_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _fake_anthropic(monkeypatch)
    llm = AnthropicLLM(_settings(tmp_path, mode="live"))
    out = llm.classify("msg-001", "SYSTEM\n\n### INPUT\nUSER TEXT")
    assert out == '{"intent": "order_status"}'
    assert source_of(out, "?") == "live (Anthropic API, claude-haiku-5-5-20990101)"
    assert seen["client_kwargs"]["timeout"] > 0 and seen["client_kwargs"]["max_retries"] >= 1
    call = seen["messages"].calls[0]
    assert call["system"] == "SYSTEM" and call["messages"][0]["content"] == "USER TEXT"
    assert json.loads((tmp_path / "data" / "live_spend.json").read_text())["usd"] > 0


def test_live_spend_cap_fails_closed_instead_of_replaying(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _fake_anthropic(monkeypatch)
    (tmp_path / "data").mkdir(parents=True)
    (tmp_path / "data" / "live_spend.json").write_text('{"usd": 99}')
    llm = AnthropicLLM(_settings(tmp_path, mode="live", spend_cap_usd=5.0))
    out = llm.classify("msg-001", "S\n\n### INPUT\nU")  # msg-001 HAS a recording: it must NOT be replayed
    assert out == ""
    assert "spend cap" in source_of(out, "?")
    assert seen["messages"].calls == []


def test_live_error_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_anthropic(monkeypatch, "error")
    out = AnthropicLLM(_settings(tmp_path, mode="live")).draft("msg-001", "S\n\n### INPUT\nU")
    assert out == "" and "TimeoutError" in source_of(out, "?")


def test_pipeline_records_ai_source_per_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_anthropic(monkeypatch)
    s = _settings(tmp_path, mode="live")
    pipe = Pipeline(s)
    msg = json.loads((s.fixtures_dir / "inbox" / "msg-001.json").read_text(encoding="utf-8"))
    rec = pipe.ingest([msg])[0]
    assert rec["ai_source"]["classify"].startswith("live (Anthropic API")


def test_offline_message_without_recording_says_why(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    pipe = Pipeline(s)
    msg = json.loads((s.fixtures_dir / "inbox" / "msg-001.json").read_text(encoding="utf-8"))
    rec = pipe.ingest([{**msg, "id": "msg-990"}])[0]
    assert rec["status"] == "needs_human"
    assert any("no AI output" in r for r in rec["reasons"]), rec["reasons"]
    assert rec["ai_source"]["classify"].startswith("none")


def test_recorded_answer_names_its_origin(tmp_path: Path) -> None:
    llm = RecordedLLM(PROJECT_ROOT / "fixtures" / "llm_recordings" / "inbox", tmp_path / "log.jsonl")
    assert source_of(llm.classify("msg-001", "p"), "?").startswith("recorded")


def test_mode_endpoint_labels(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from support_agent.app import create_app
    hosts = ("testserver",)
    for mode, expected in (("offline", "OFFLINE"), ("claude-cli", "Claude Code CLI")):
        client = TestClient(create_app(_settings(tmp_path / mode, mode=mode, host_allowlist=hosts)))
        body = client.get("/api/mode").json()
        assert body["mode"] == mode and expected in body["label"]


def test_claude_cli_mode_falls_back_when_cli_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    from support_agent import config
    monkeypatch.setenv("SUPPORT_AGENT_MODE", "claude-cli")
    monkeypatch.setattr(config.shutil, "which", lambda name: None)
    s = config.load_settings()
    assert s.mode == "offline" and "claude" in s.mode_note


# ---------- ClaudeCodeCLILLM with a fake subprocess ----------


class _FakeRun:
    def __init__(self, stdout: str = "", returncode: int = 0, exc: Exception | None = None) -> None:
        self.stdout, self.returncode, self.exc = stdout, returncode, exc
        self.cmd: list[str] = []
        self.kwargs: dict[str, Any] = {}
        self.system_prompt = ""

    def __call__(self, cmd: list[str], **kwargs: Any) -> Any:
        self.cmd, self.kwargs = cmd, kwargs
        self.system_prompt = Path(cmd[cmd.index("--system-prompt-file") + 1]).read_text(encoding="utf-8")
        if self.exc:
            raise self.exc
        return types.SimpleNamespace(returncode=self.returncode, stdout=self.stdout, stderr="")


CLI_OK = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": '{"intent": "other"}',
                     "modelUsage": {"claude-haiku-5-5": {"inputTokens": 2}}})


def test_cli_call_shape_and_result(tmp_path: Path) -> None:
    run = _FakeRun(CLI_OK)
    llm = ClaudeCodeCLILLM(_settings(tmp_path, mode="claude-cli"), runner=run, exe="claude")
    out = llm.classify("msg-001", "SYSTEM TEXT\n\n### INPUT\nUSER TEXT")
    assert out == '{"intent": "other"}'
    assert source_of(out, "?") == "claude-code-cli (claude-haiku-5-5)"
    cmd = run.cmd
    assert cmd[:2] == ["claude", "-p"] and cmd[cmd.index("--output-format") + 1] == "json"
    assert cmd[cmd.index("--tools") + 1] == ""  # no tools: the model cannot act
    assert "--no-session-persistence" in cmd and "--strict-mcp-config" in cmd
    assert cmd[cmd.index("--model") + 1] == "claude-haiku-5-5"
    assert run.system_prompt == "SYSTEM TEXT"
    assert run.kwargs["input"] == "USER TEXT" and run.kwargs["timeout"] > 0


@pytest.mark.parametrize("run,why", [
    (_FakeRun("", 1), "exit"),
    (_FakeRun("not json"), "non-JSON"),
    (_FakeRun(json.dumps({"subtype": "error", "is_error": True, "result": "x"})), "error"),
    (_FakeRun(exc=subprocess.TimeoutExpired("claude", 1)), "timed out"),
])
def test_cli_failures_fail_closed(tmp_path: Path, run: _FakeRun, why: str) -> None:
    llm = ClaudeCodeCLILLM(_settings(tmp_path, mode="claude-cli"), runner=run, exe="claude")
    out = llm.draft("m", "S\n\n### INPUT\nU")
    assert out == "" and why in source_of(out, "?")


# ---------- compose passes the mode and key through ----------


def test_compose_passes_mode_and_key_through() -> None:
    text = (PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "SUPPORT_AGENT_MODE: ${SUPPORT_AGENT_MODE:-offline}" in text
    assert "ANTHROPIC_API_KEY: ${ANTHROPIC_API_KEY:-}" in text


def test_live_answer_carries_measured_usage_and_can_be_recorded_for_replay(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_anthropic(monkeypatch)
    rec_dir = tmp_path / "rec"
    llm = AnthropicLLM(_settings(tmp_path, mode="live"), record_dir=rec_dir)
    out = llm.classify("ho-001", "S\n\n### INPUT\nU")
    assert getattr(out, "usage") == {"input_tokens": 1000, "output_tokens": 200}
    spent = json.loads((tmp_path / "data" / "live_spend.json").read_text())["usd"]
    assert spent == pytest.approx((1000 * 0.10 + 200 * 0.50) / 1e6)  # list price x reported usage
    replay = RecordedLLM(rec_dir, tmp_path / "log.jsonl", _settings(tmp_path).live_model).classify(
        "ho-001", "S\n\n### INPUT\nU")
    assert str(replay) == str(out) and getattr(replay, "usage") == {"input_tokens": 1000, "output_tokens": 200}
    assert source_of(replay, "?").startswith("recorded (anthropic-api")
