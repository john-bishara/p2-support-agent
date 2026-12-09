"""P2V2_LEARNED_GUARD=replay (CI and E2E): the app replays the real Wolf model's recorded scores and refuses any text
it has no score for. An unseen text is never scored 0 (that would wave every new message past the learned layer)."""

import json
from typing import Any

import pytest
from conftest import APP_JWT_SECRET, chat_socket
from fastapi.testclient import TestClient

from support_v2.agent.injection_guard import check_injection
from support_v2.agent.wolf_guard import EXTRA_RECORDING, RECORDING, RecordedWolf, StaleWolfRecording, text_sha256
from support_v2.app import AppOverrides, _learned_guard
from support_v2.core.config import Settings
from support_v2.core.jwt_auth import issue_session_jwt

SECRET = "replay-test-secret-" + "x" * 24  # pragma: allowlist secret


def _until_done(ws: Any) -> list[dict[str, Any]]:
    events = []
    while True:
        events.append(ws.receive_json())
        if events[-1]["type"] == "done":
            return events


def _recorded_clean_text() -> str:
    """A text the replay knows, that the rules pass and Wolf does not flag (from the e2e/CI extra recording)."""
    rec = RecordedWolf.load_for_replay()
    extra = json.loads(EXTRA_RECORDING.read_text(encoding="utf-8"))
    for text in extra["texts"]:
        if not check_injection(text).flagged and not rec.flags(rec.score(text)):
            return str(text)
    raise AssertionError("the extra recording holds no clean text")


def test_replay_mode_is_a_setting_and_builds_the_recording() -> None:
    assert Settings(jwt_secret=SECRET, learned_guard="replay").learned_guard == "replay"
    assert Settings(jwt_secret=SECRET, learned_guard="1").learned_guard == "on"
    assert Settings(jwt_secret=SECRET, learned_guard="0").learned_guard == "off"
    guard = _learned_guard(Settings(jwt_secret=SECRET, learned_guard="replay"), AppOverrides())
    assert isinstance(guard, RecordedWolf)


def test_replay_refuses_unseen_text_and_never_scores_it_zero() -> None:
    rec = RecordedWolf.load_for_replay()
    with pytest.raises(StaleWolfRecording):
        rec.score("a text that nobody ever recorded " + "z" * 10)


def test_the_extra_recording_is_pinned_like_the_main_one() -> None:
    main = json.loads(RECORDING.read_text(encoding="utf-8"))
    extra = json.loads(EXTRA_RECORDING.read_text(encoding="utf-8"))
    for key in ("model", "revision", "files", "threshold", "strict"):
        assert extra[key] == main[key], key
    assert set(extra["scores"]) == {text_sha256(t) for t in extra["texts"]}
    assert not set(extra["scores"]) & set(main["scores"]) or all(
        extra["scores"][k] == main["scores"][k] for k in set(extra["scores"]) & set(main["scores"])
    )


def test_an_unseen_message_is_refused_in_replay_mode(make_app: Any) -> None:
    token = issue_session_jwt("c-test-1", "replay-1", APP_JWT_SECRET)
    with TestClient(make_app(guard_mode="replay")) as client, chat_socket(client, "replay-1", token) as ws:
        ws.send_json({"text": "Hello, an entirely new sentence the recording never saw 7731."})
        events = _until_done(ws)
    kinds = [e["type"] for e in events]
    assert "token" not in kinds  # never answered
    assert events[-1]["payload"]["status"] == "error"
    assert {"type": "guardrail_event", "payload": {"kind": "guardrail_unavailable"}} in events


async def test_a_recorded_clean_message_is_answered_in_replay_mode(make_app: Any, make_order: Any) -> None:
    await make_order("1001", "c-test-1")
    text = _recorded_clean_text()
    token = issue_session_jwt("c-test-1", "replay-2", APP_JWT_SECRET)
    with TestClient(make_app(guard_mode="replay")) as client, chat_socket(client, "replay-2", token) as ws:
        ws.send_json({"text": text})
        events = _until_done(ws)
    assert events[-1]["payload"]["status"] != "error"
    assert {"type": "guardrail_event", "payload": {"kind": "guardrail_unavailable"}} not in events
