"""LLM clients. Offline: recorded outputs, found by message ID and checked against a hash of the exact request.
Live: Anthropic API behind a flag + spend cap.
claude-cli: the locally installed Claude Code CLI (developer's own subscription; local testing only).

Every request (offline too) is appended to a JSONL log. Callers pass ONLY masked text.
Every answer carries its source (`source_of(answer)`), so the UI shows per answer where it came from. Any failure
(missing or stale recording, spend cap, timeout, API or CLI error) returns an empty answer, which fails closed
downstream.

Stale recordings: a live recording stores `prompt_sha256`, the hash of what was sent (model, system prompt, messages,
tool definitions; `request_key`; max_tokens is left out). A live recording without a hash is never replayed.
On replay the same hash is computed from today's prompt. If they differ (someone
edited a prompt, a tool description, the model or the data the prompt is built from), the recording is not used:
the answer is empty ("stale recording: re-record"), so the eval numbers change and CI's eval check fails. Older
recordings without a hash (the Claude Code CLI and scripted ones) are replayed as before; they are not checked.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from . import costs
from .config import Settings
from .db import now_iso


class Answer(str):
    """Model output text plus where it came from (e.g. "recorded", "live (Anthropic API, <model>)")."""

    source: str
    usage: dict[str, int]
    latency_ms: float | None

    def __new__(cls, text: str, source: str, usage: dict[str, int] | None = None,
                latency_ms: float | None = None) -> Answer:
        obj = super().__new__(cls, text)
        obj.source = source
        obj.usage = usage or {}  # token counts reported by the model call, when there was one
        obj.latency_ms = latency_ms  # wall time of the model call (live), or as recorded during the live run
        return obj


def source_of(answer: str, default: str) -> str:
    return str(getattr(answer, "source", default))


class LLMClient(Protocol):
    mode: str

    def classify(self, message_id: str, prompt: str) -> str: ...
    def draft(self, message_id: str, prompt: str) -> str: ...
    def ask(self, kind: str, message_id: str, prompt: str) -> str: ...


class _Logger:
    _lock = threading.Lock()

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path

    def log(self, kind: str, message_id: str, mode: str, prompt: str) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"ts": now_iso(), "kind": kind, "message_id": message_id, "mode": mode,
                           "prompt": prompt}, ensure_ascii=False)
        with self._lock, self.log_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


STALE = "none: stale recording (the prompt, model or tools changed since it was recorded: re-record it)"


def request_key(model: str, system: str, messages: list[dict[str, Any]],
                tools: list[dict[str, Any]] | None = None) -> str:
    """sha256 of what decides a model call's answer: model, system prompt, messages and tool definitions.
    max_tokens is left out (a constant per call kind here); changing it does not make a recording stale."""
    blob = json.dumps({"model": model, "system": system, "messages": messages, "tools": tools or []},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def prompt_key(model: str, prompt: str) -> str:
    """request_key of a pipeline prompt ("<system>\n\n### INPUT\n<user>"), as AnthropicLLM sends it."""
    system, user = _split_prompt(prompt)
    return request_key(model, system, [{"role": "user", "content": user}])


def _split_prompt(prompt: str) -> tuple[str, str]:
    system, _, user = prompt.partition("\n\n### INPUT\n")
    return system, (user or prompt)


class RecordedLLM:
    """Replays fixtures/llm_recordings/<split>/<message_id>.json. A missing or stale recording yields '' (fails
    closed). `model` is the model the live call would use; it is part of the request hash."""

    mode = "offline"

    def __init__(self, recordings_dir: Path, log_path: Path, model: str | None = None) -> None:
        self.recordings_dir = recordings_dir
        self.model = model
        self._logger = _Logger(log_path)
        self.stale: list[tuple[str, str]] = []  # (message_id, kind) of recordings whose request hash no longer matches

    def _recording(self, message_id: str) -> dict[str, Any]:
        path = self.recordings_dir / f"{message_id}.json"
        if not path.resolve().is_relative_to(self.recordings_dir.resolve()) or not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}

    def _answer(self, kind: str, message_id: str, prompt: str) -> Answer:
        self._logger.log(kind, message_id, self.mode, prompt)
        rec = self._recording(message_id)
        if not isinstance(rec.get(kind), dict):
            return Answer("", "none: no recorded AI output for this message (offline mode replays recordings "
                              "of the fixture messages only)")
        expected = rec[kind].get("prompt_sha256")
        # A live (Anthropic API) recording must carry its hash: one without it cannot be checked, so it is not used.
        unhashed_live = expected is None and rec.get("source") == "anthropic-api"
        if unhashed_live or (expected is not None
                             and expected != prompt_key(self.model or str(rec.get("model", "")), prompt)):
            self.stale.append((message_id, kind))
            return Answer("", STALE)
        origin = ", ".join(str(rec[k]) for k in ("source", "model") if rec.get(k))
        # Usage counts as measured API usage only if the recording came from the Anthropic API (the Claude Code CLI
        # reports its own usage, which includes the CLI's framing and is not what the API would bill).
        usage = rec[kind].get("usage") if rec.get("source") == "anthropic-api" else None
        latency = rec[kind].get("latency_ms")
        return Answer(str(rec[kind].get("raw", "")), f"recorded ({origin})" if origin else "recorded",
                      usage if isinstance(usage, dict) else None,
                      float(latency) if isinstance(latency, int | float) else None)

    def classify(self, message_id: str, prompt: str) -> str:
        return self._answer("classify", message_id, prompt)

    def draft(self, message_id: str, prompt: str) -> str:
        return self._answer("draft", message_id, prompt)

    def kb_answer(self, question_id: str, prompt: str) -> str:
        return self._answer("kb", question_id, prompt)

    def ask(self, kind: str, message_id: str, prompt: str) -> str:
        """Any other recorded call kind ("escalation", "claims")."""
        return self._answer(kind, message_id, prompt)


def save_recording(record_dir: Path, message_id: str, kind: str, payload: dict[str, Any], model: str) -> None:
    """Append one live answer to fixtures-style recordings, so an offline run can replay it (with its measured
    usage) later. One file per message: {"message_id", "model", "source", "recorded_at", <kind>: payload}."""
    record_dir.mkdir(parents=True, exist_ok=True)
    path = record_dir / f"{message_id}.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.update({"message_id": message_id, "model": model, "source": "anthropic-api",
                 "recorded_at": now_iso()[:10], kind: payload})
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class SpendMeter:
    """Running total of live spend in a JSON file, priced from the API's reported usage. The pipeline's calls and the
    agent's calls share the file; one lock for the whole process keeps their updates from overwriting each other."""

    _lock = threading.Lock()  # class-level: shared by every meter in this process

    def __init__(self, path: Path, cap_usd: float) -> None:
        self.path = path
        self.cap = cap_usd

    def spent(self) -> float:
        if not self.path.exists():
            return 0.0
        try:
            return float(json.loads(self.path.read_text(encoding="utf-8")).get("usd", 0.0))
        except (ValueError, AttributeError):
            return float("inf")  # unreadable spend file: fail closed (no further calls)

    def over_cap(self) -> bool:
        with self._lock:
            return self.spent() >= self.cap

    def add(self, usage: dict[str, int], model: str | None = None) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            total = self.spent() + costs.usage_cost_usd(usage, model)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"usd": round(total, 6)}), encoding="utf-8")
            os.replace(tmp, self.path)  # atomic: a reader never sees a half-written file


def usage_dict(usage: Any) -> dict[str, int]:
    """The SDK's usage object as a plain dict of token counts (only the *_tokens integer fields)."""
    fields = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    return {f: int(getattr(usage, f)) for f in fields if isinstance(getattr(usage, f, None), int)}


class AnthropicLLM:
    """Live mode. Once the measured spend reaches the cap it stops calling and fails closed (it never silently
    replays recordings while the app says LIVE: review finding 12)."""

    mode = "live"

    def __init__(self, settings: Settings, record_dir: Path | None = None, max_tokens: int = 2000,
                 effort: str | None = None) -> None:
        import anthropic  # imported lazily: offline runs never touch the SDK

        # reads ANTHROPIC_API_KEY from the environment; bounded wait and SDK-level retries on transient errors
        self._client = anthropic.Anthropic(timeout=settings.live_timeout_s, max_retries=2)
        self._model = settings.live_model
        self._meter = SpendMeter(settings.spend_file, settings.spend_cap_usd)
        self._logger = _Logger(settings.llm_log_path)
        self._record_dir = record_dir
        self._max_tokens = max_tokens
        self._extra: dict[str, Any] = {"output_config": {"effort": effort}} if effort else {}

    def _call(self, kind: str, message_id: str, prompt: str) -> Answer:
        if self._meter.over_cap():
            return Answer("", f"none: live spend cap (USD {self._meter.cap:g}) reached, no model call made")
        self._logger.log(kind, message_id, self.mode, prompt)
        system, user = _split_prompt(prompt)
        started = time.perf_counter()
        try:
            resp = self._client.messages.create(
                model=self._model, max_tokens=self._max_tokens, system=system,
                messages=[{"role": "user", "content": user}], **self._extra)
        except Exception as exc:  # any SDK / network error fails closed with its type as the reason
            return Answer("", f"none: live call failed ({type(exc).__name__})")
        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        usage = usage_dict(resp.usage)
        self._meter.add(usage, self._model)
        text = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "text") == "text")
        model = getattr(resp, "model", None) or self._model
        if self._record_dir is not None:
            save_recording(self._record_dir, message_id, kind,
                           {"raw": text, "usage": usage, "latency_ms": latency_ms,
                            "prompt_sha256": prompt_key(self._model, prompt)}, str(model))
        return Answer(text, f"live (Anthropic API, {model})", usage, latency_ms)

    def classify(self, message_id: str, prompt: str) -> str:
        return self._call("classify", message_id, prompt)

    def draft(self, message_id: str, prompt: str) -> str:
        return self._call("draft", message_id, prompt)

    def kb_answer(self, question_id: str, prompt: str) -> str:
        return self._call("kb", question_id, prompt)

    def ask(self, kind: str, message_id: str, prompt: str) -> str:
        return self._call(kind, message_id, prompt)


Runner = Callable[..., Any]


class ClaudeCodeCLILLM:
    """claude-cli mode: one non-interactive `claude -p` call per request, on the developer's own Claude Code
    subscription. For LOCAL TESTING ONLY (host, not Docker); clients use their own API key (live mode).

    No tools, no MCP servers, no settings, skills or session files: the model can only return text. The system
    prompt goes in a temp file and the (masked) user text on stdin, in an empty temp working directory."""

    mode = "claude-cli"

    def __init__(self, settings: Settings, runner: Runner = subprocess.run, exe: str | None = None) -> None:
        self._exe = exe or shutil.which("claude") or "claude"
        self._model = settings.live_model
        self._timeout = settings.live_timeout_s * 2  # CLI start-up adds a few seconds
        self._runner = runner
        self._logger = _Logger(settings.llm_log_path)

    def _call(self, kind: str, message_id: str, prompt: str) -> Answer:
        self._logger.log(kind, message_id, self.mode, prompt)
        system, user = _split_prompt(prompt)
        with tempfile.TemporaryDirectory(prefix="support-agent-cli-") as wd:
            system_file = Path(wd) / "system.txt"
            system_file.write_text(system, encoding="utf-8")
            cmd = [self._exe, "-p", "--output-format", "json", "--model", self._model,
                   "--system-prompt-file", str(system_file), "--tools", "", "--strict-mcp-config",
                   "--disable-slash-commands", "--no-session-persistence", "--setting-sources", ""]
            try:
                proc = self._runner(cmd, input=user, capture_output=True, text=True, encoding="utf-8",
                                    timeout=self._timeout, cwd=wd, check=False)
            except subprocess.TimeoutExpired:
                return Answer("", f"none: claude CLI timed out after {self._timeout:g}s")
            except OSError as exc:
                return Answer("", f"none: claude CLI could not start ({type(exc).__name__})")
        if proc.returncode != 0:
            return Answer("", f"none: claude CLI exit code {proc.returncode}")
        try:
            data = json.loads(proc.stdout)
        except ValueError:
            return Answer("", "none: claude CLI returned non-JSON output")
        if not isinstance(data, dict) or data.get("is_error") or data.get("subtype") != "success":
            return Answer("", "none: claude CLI reported an error")
        model = next(iter(data.get("modelUsage") or {}), self._model)
        raw_usage = data.get("usage")
        raw_usage = raw_usage if isinstance(raw_usage, dict) else {}
        usage = {k: int(v) for k, v in raw_usage.items() if k.endswith("_tokens") and isinstance(v, int)}
        return Answer(str(data.get("result", "")), f"claude-code-cli ({model})", usage)

    def classify(self, message_id: str, prompt: str) -> str:
        return self._call("classify", message_id, prompt)

    def draft(self, message_id: str, prompt: str) -> str:
        return self._call("draft", message_id, prompt)

    def kb_answer(self, question_id: str, prompt: str) -> str:
        return self._call("kb", question_id, prompt)

    def ask(self, kind: str, message_id: str, prompt: str) -> str:
        return self._call(kind, message_id, prompt)


def build_llm(settings: Settings, split: str = "inbox") -> LLMClient:
    if settings.mode == "live":
        return AnthropicLLM(settings)
    if settings.mode == "claude-cli":
        return ClaudeCodeCLILLM(settings)
    return RecordedLLM(settings.fixtures_dir / "llm_recordings" / split, settings.llm_log_path, settings.live_model)
