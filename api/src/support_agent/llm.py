"""LLM clients. Offline: recorded outputs keyed by message ID. Live: Anthropic API behind a flag + spend cap.

Every request (offline too) is appended to a JSONL log. Callers pass ONLY masked text.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Protocol

from .config import Settings
from .db import now_iso

# Estimated USD per million tokens for the live model (ESTIMATE; used only for the spend cap).
EST_PRICE_IN_PER_MTOK = 1.0
EST_PRICE_OUT_PER_MTOK = 5.0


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

    def classify(self, message_id: str, prompt: str) -> str:
        self._logger.log("classify", message_id, self.mode, prompt)
        return str(self._recording(message_id).get("classify", {}).get("raw", ""))

    def draft(self, message_id: str, prompt: str) -> str:
        self._logger.log("draft", message_id, self.mode, prompt)
        return str(self._recording(message_id).get("draft", {}).get("raw", ""))


class AnthropicLLM:
    """Live mode. Falls back to the recordings once the estimated spend reaches the cap."""

    mode = "live"

    def __init__(self, settings: Settings, fallback: RecordedLLM) -> None:
        import anthropic  # imported lazily: offline runs never touch the SDK

        self._client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from the environment
        self._model = settings.live_model
        self._cap = settings.spend_cap_usd
        self._spend_path = settings.data_dir / "live_spend.json"
        self._fallback = fallback
        self._logger = _Logger(settings.llm_log_path)

    def _spent(self) -> float:
        if not self._spend_path.exists():
            return 0.0
        return float(json.loads(self._spend_path.read_text(encoding="utf-8")).get("usd", 0.0))

    def _call(self, kind: str, message_id: str, prompt: str) -> str:
        if self._spent() >= self._cap:
            return getattr(self._fallback, kind)(message_id, prompt)  # type: ignore[no-any-return]
        self._logger.log(kind, message_id, self.mode, prompt)
        system, _, user = prompt.partition("\n\n### INPUT\n")
        resp = self._client.messages.create(
            model=self._model, max_tokens=800, system=system,
            messages=[{"role": "user", "content": user or prompt}],
        )
        usd = (resp.usage.input_tokens * EST_PRICE_IN_PER_MTOK
               + resp.usage.output_tokens * EST_PRICE_OUT_PER_MTOK) / 1e6
        self._spend_path.parent.mkdir(parents=True, exist_ok=True)
        self._spend_path.write_text(json.dumps({"usd": round(self._spent() + usd, 6)}), encoding="utf-8")
        return "".join(getattr(b, "text", "") for b in resp.content)

    def classify(self, message_id: str, prompt: str) -> str:
        return self._call("classify", message_id, prompt)

    def draft(self, message_id: str, prompt: str) -> str:
        return self._call("draft", message_id, prompt)


def build_llm(settings: Settings, split: str = "inbox") -> LLMClient:
    recorded = RecordedLLM(settings.fixtures_dir / "llm_recordings" / split, settings.llm_log_path)
    if settings.mode == "live":
        return AnthropicLLM(settings, recorded)
    return recorded
