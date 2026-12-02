"""LLM clients. Offline: recorded outputs keyed by message ID. Live: Anthropic API behind a flag + spend cap.
claude-cli: the locally installed Claude Code CLI (developer's own subscription; local testing only).

Every request (offline too) is appended to a JSONL log. Callers pass ONLY masked text.
Every answer carries its source (`source_of(answer)`), so the UI shows per answer where it came from. Any failure
(missing recording, spend cap, timeout, API or CLI error) returns an empty answer, which fails closed downstream.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from .config import Settings
from .db import now_iso

# Estimated USD per million tokens for the live model (ESTIMATE; used only for the spend cap).
EST_PRICE_IN_PER_MTOK = 1.0
EST_PRICE_OUT_PER_MTOK = 5.0


class Answer(str):
    """Model output text plus where it came from (e.g. "recorded", "live (Anthropic API, <model>)")."""

    source: str
    usage: dict[str, int]

    def __new__(cls, text: str, source: str, usage: dict[str, int] | None = None) -> Answer:
        obj = super().__new__(cls, text)
        obj.source = source
        obj.usage = usage or {}  # token counts reported by the model call, when there was one
        return obj


def source_of(answer: str, default: str) -> str:
    return str(getattr(answer, "source", default))


class LLMClient(Protocol):
    mode: str

    def classify(self, message_id: str, prompt: str) -> str: ...
    def draft(self, message_id: str, prompt: str) -> str: ...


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


def _split_prompt(prompt: str) -> tuple[str, str]:
    system, _, user = prompt.partition("\n\n### INPUT\n")
    return system, (user or prompt)


class RecordedLLM:
    """Replays fixtures/llm_recordings/<split>/<message_id>.json. A missing recording yields '' (fails closed)."""

    mode = "offline"

    def __init__(self, recordings_dir: Path, log_path: Path) -> None:
        self.recordings_dir = recordings_dir
        self._logger = _Logger(log_path)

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
        origin = ", ".join(str(rec[k]) for k in ("source", "model") if rec.get(k))
        return Answer(str(rec[kind].get("raw", "")), f"recorded ({origin})" if origin else "recorded")

    def classify(self, message_id: str, prompt: str) -> str:
        return self._answer("classify", message_id, prompt)

    def draft(self, message_id: str, prompt: str) -> str:
        return self._answer("draft", message_id, prompt)

    def kb_answer(self, question_id: str, prompt: str) -> str:
        return self._answer("kb", question_id, prompt)


class AnthropicLLM:
    """Live mode. Once the estimated spend reaches the cap it stops calling and fails closed (it never silently
    replays recordings while the app says LIVE: review finding 12)."""

    mode = "live"

    def __init__(self, settings: Settings) -> None:
        import anthropic  # imported lazily: offline runs never touch the SDK

        # reads ANTHROPIC_API_KEY from the environment; bounded wait and SDK-level retries on transient errors
        self._client = anthropic.Anthropic(timeout=settings.live_timeout_s, max_retries=2)
        self._model = settings.live_model
        self._cap = settings.spend_cap_usd
        self._spend_path = settings.data_dir / "live_spend.json"
        self._logger = _Logger(settings.llm_log_path)

    def _spent(self) -> float:
        if not self._spend_path.exists():
            return 0.0
        return float(json.loads(self._spend_path.read_text(encoding="utf-8")).get("usd", 0.0))

    def _call(self, kind: str, message_id: str, prompt: str) -> Answer:
        if self._spent() >= self._cap:
            return Answer("", f"none: live spend cap (USD {self._cap:g}) reached, no model call made")
        self._logger.log(kind, message_id, self.mode, prompt)
        system, user = _split_prompt(prompt)
        try:
            resp = self._client.messages.create(
                model=self._model, max_tokens=800, system=system, messages=[{"role": "user", "content": user}])
        except Exception as exc:  # any SDK / network error fails closed with its type as the reason
            return Answer("", f"none: live call failed ({type(exc).__name__})")
        usd = (resp.usage.input_tokens * EST_PRICE_IN_PER_MTOK
               + resp.usage.output_tokens * EST_PRICE_OUT_PER_MTOK) / 1e6
        self._spend_path.parent.mkdir(parents=True, exist_ok=True)
        self._spend_path.write_text(json.dumps({"usd": round(self._spent() + usd, 6)}), encoding="utf-8")
        text = "".join(getattr(b, "text", "") for b in resp.content)
        return Answer(text, f"live (Anthropic API, {getattr(resp, 'model', None) or self._model})")

    def classify(self, message_id: str, prompt: str) -> str:
        return self._call("classify", message_id, prompt)

    def draft(self, message_id: str, prompt: str) -> str:
        return self._call("draft", message_id, prompt)

    def kb_answer(self, question_id: str, prompt: str) -> str:
        return self._call("kb", question_id, prompt)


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


def build_llm(settings: Settings, split: str = "inbox") -> LLMClient:
    if settings.mode == "live":
        return AnthropicLLM(settings)
    if settings.mode == "claude-cli":
        return ClaudeCodeCLILLM(settings)
    return RecordedLLM(settings.fixtures_dir / "llm_recordings" / split, settings.llm_log_path)
