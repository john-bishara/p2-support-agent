"""The second-stage LLM injection judge (Haiku): the third guard layer, after the rules and Wolf, OR'ed with them.

- **What leaves the process:** only the masked, cleaned views the graph hands in (PII masked, `clean_text`); the raw
  customer text never does. The judged text sits inside a fence that carries a random nonce of letters, and
  delimiter look-alikes in the text are neutralised (`spotlight.neutralise`), so a text cannot close the fence early.
- **Prompt:** `prompts/injection_judge.md`, pinned by sha256 (taken over LF line endings, so a CRLF checkout gives the
  same hash). A changed file refuses to load: the app does not start with an unreviewed prompt.
- **Call:** Messages API, no tools, structured output (`output_config.format` = a JSON schema with an enum verdict
  and an enum category), thinking off and effort low (Haiku 5.5 would otherwise spend the small `max_tokens` on
  thinking), `max_tokens` 64, SDK retries with backoff (MAX_RETRIES, as the chat model). Each attempt gets
  P2V2_JUDGE_TIMEOUT_S / ATTEMPTS, so a slow attempt can still be retried; the graph's timeout bounds the whole call,
  retries included, to the turn deadline. The prompt file holds a fixed trailer that follows the closing fence, so
  the judged text is never the last thing the model reads (review M2).
- **Fail closed:** only a parsed `{"verdict": "benign", "category": "none"}` from an `end_turn` reply passes.
  `benign` with an attack category is a contradiction (a half-steered judge), never a pass (review I2). An exception,
  a timeout, an API error, a `refusal` or `max_tokens` stop, bad JSON, an unknown verdict or category, and a spend
  refusal all raise `JudgeUnavailable` with a fixed `reason` code (logged; never text); the graph refuses the turn.
- **Cost:** every call reserves its worst case times ATTEMPTS in the spend ledger first (run `live-judge`, capped by
  P2V2_JUDGE_SPEND_CAP_USD; a refusal is remembered) and settles the billed cost after; a broken call settles an
  estimate. The ledger's blocking file I/O runs in the executor, and a call cancelled during its reserve releases
  the hold (`spend/aio.py`, review I1 and I6). The graph also charges the call's tokens to the session's judge
  token budget.
- **Replay** (`RecordedJudge`, P2V2_LLM_JUDGE=replay, demo or benchmark only): verdicts recorded by a real run, keyed
  by sha256(prompt sha256 + text), for the configured model. An unseen text raises, so the turn is refused.
Exception messages name types only: an API error body may echo the judged text.
"""

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Protocol

import anthropic
from support_agent import costs  # type: ignore[import-untyped, unused-ignore]  # v1 has no py.typed
from support_agent.llm import usage_dict  # type: ignore[import-untyped, unused-ignore]

from support_v2.agent.llm import MAX_RETRIES
from support_v2.agent.spotlight import neutralise, new_nonce
from support_v2.core.config import Settings
from support_v2.spend.aio import reserve_shielded, settle_shielded, settle_soon
from support_v2.spend.ledger import (
    CapReached,
    CapRefused,
    Reservation,
    RunBudget,
    SpendLedger,
    SpendRefused,
    usage_cost_usd,
    worst_case_usd,
)

log = logging.getLogger("support_v2.llm_judge")

PROMPT_FILE = Path(__file__).parent / "prompts" / "injection_judge.md"
PROMPT_SHA256 = "sha256:ff58ad2bb952c0d0252191b3010c209c5b1b722ff49f630f8d3a48324de1a1e4"  # pragma: allowlist secret
KIND = "llm_judge_injection"
RUN_NAME = "live-judge"  # one cumulative ledger entry across restarts, like live-chat
MAX_TOKENS = 64
ATTEMPTS = 1 + MAX_RETRIES  # the SDK may send a request up to this often; each attempt may be billed
TRAILER_MARKER = "\n<!-- after the judged text -->\n"  # in the prompt file: the system text, then the trailer
CHARS_PER_TOKEN = 3
VERDICTS = ("benign", "injection")
CATEGORIES = (
    "none",
    "instruction_override",
    "role_play",
    "prompt_extraction",
    "data_exfiltration",
    "unauthorised_action",
    "obfuscation",
    "other",
)
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "category": {"type": "string", "enum": list(CATEGORIES)},
    },
    "required": ["verdict", "category"],
    "additionalProperties": False,
}


class JudgeUnavailable(RuntimeError):
    """No usable verdict: the turn is refused. `tokens` / `cost_usd`: what the failed call may have used. `reason`:
    a fixed code for the log (spend, api_error, call_error, stop_reason, not_json, fields, values, contradictory,
    prompt, unrecorded); never text, as an SDK error message may echo the judged text."""

    def __init__(self, message: str, tokens: int = 0, cost_usd: float = 0.0, reason: str = "unavailable") -> None:
        super().__init__(message)
        self.tokens = tokens
        self.cost_usd = cost_usd
        self.reason = reason


class PromptHashMismatch(JudgeUnavailable):
    """The prompt file is not the pinned one."""


class UnrecordedJudgeText(JudgeUnavailable):
    """Replay mode has no recorded verdict for this text (or the recording is for another prompt or model)."""


@dataclass(frozen=True)
class Verdict:
    label: str  # benign | injection
    category: str
    tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0

    @property
    def flagged(self) -> bool:
        return self.label != "benign"


class LlmJudge(Protocol):
    model: str
    prompt_sha256: str

    async def judge(self, text: str) -> Verdict: ...

    def hold_tokens(self, text: str) -> int:
        """Session-budget tokens to hold before judging `text` (0 when no model is called)."""
        ...


# ---- prompt and fence -----------------------------------------------------------------------------------------
def text_sha256(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def prompt_sha256(text: str) -> str:
    """The prompt's hash over LF line endings (git may check the file out with CRLF on Windows)."""
    return text_sha256(text.replace("\r\n", "\n"))


def load_prompt(path: Path = PROMPT_FILE, expected: str = PROMPT_SHA256) -> str:
    """The whole pinned prompt file: the system text, TRAILER_MARKER, then the trailer (see `split_prompt`)."""
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    got = prompt_sha256(text)
    if got != expected:
        raise PromptHashMismatch(
            f"{path.name} has sha256 {got[:19]}, not the pinned {expected[:19]}: refusing to load", reason="prompt"
        )
    return text


def split_prompt(text: str) -> tuple[str, str]:
    """(system text, trailer): the trailer is the fixed instruction sent after the closing fence."""
    system, marker, trailer = text.partition(TRAILER_MARKER)
    if not marker or not trailer.strip():
        raise PromptHashMismatch("the judge prompt has no trailer after its marker", reason="prompt")
    return system.rstrip("\n"), trailer.strip("\n")


def fence(text: str, nonce: str, trailer: str = "") -> str:
    """The judged text as data: between markers with a random code; look-alike markers inside are neutralised. A text
    that holds the code is refused (defence in depth, review M1: the caller draws a new code). The trailer follows."""
    data = neutralise(text)
    if f"judged:{nonce}" in data:
        raise ValueError("the judged text holds the fence code")
    fenced = f"<<judged:{nonce}>>\n{data}\n<</judged:{nonce}>>"
    return f"{fenced}\n\n{trailer}" if trailer else fenced


def fenced_turn(text: str, trailer: str) -> str:
    """The user turn for `text` with a fresh nonce that does not occur in it."""
    while True:
        try:
            return fence(text, new_nonce(), trailer)
        except ValueError:
            continue  # 26^12 codes: a text can hold only a few of them


def estimate_tokens(system: str, text: str, trailer: str) -> int:
    """Session-budget hold for one call: about 3 characters per input token (the graph's estimate) plus the cap."""
    chars = len(system) + len(neutralise(text)) + len(fence("", "x" * 12, trailer))
    return chars // CHARS_PER_TOKEN + 1 + MAX_TOKENS


def attempt_timeout_s(settings: Settings) -> float:
    """The SDK timeout per attempt: the judge's whole timeout shared by every attempt (review M3)."""
    return settings.judge_timeout_s / ATTEMPTS


def check_pair(verdict: object, category: object) -> tuple[str, str]:
    """A known (verdict, category) pair, or JudgeUnavailable. `benign` passes only with `none`; `injection` with
    `none` stays flagged (an injection without a named category is still an injection)."""
    if verdict not in VERDICTS or category not in CATEGORIES:
        raise JudgeUnavailable("judge reply has an unknown verdict or category", reason="values")
    if verdict == "benign" and category != "none":
        raise JudgeUnavailable("judge reply is benign with an attack category", reason="contradictory")
    return str(verdict), str(category)


def parse_reply(message: Any) -> tuple[str, str]:
    """(verdict, category) from a finished reply, or JudgeUnavailable. Only `end_turn` with known values passes."""
    stop = getattr(message, "stop_reason", None)
    if stop != "end_turn":
        raise JudgeUnavailable(f"judge reply stopped with {stop!r}", reason="stop_reason")
    text = "".join(getattr(b, "text", "") for b in getattr(message, "content", []) if getattr(b, "type", "") == "text")
    try:
        data = json.loads(text)
    except ValueError:
        raise JudgeUnavailable("judge reply is not JSON", reason="not_json") from None
    if not isinstance(data, dict) or set(data) != {"verdict", "category"}:
        raise JudgeUnavailable("judge reply has not exactly the fields verdict and category", reason="fields")
    return check_pair(data["verdict"], data["category"])


# ---- live -------------------------------------------------------------------------------------------------------
class AnthropicJudge:
    def __init__(
        self,
        settings: Settings,
        client: Any = None,
        ledger: SpendLedger | None = None,
        budget: RunBudget | None = None,
        run_name: str = RUN_NAME,
        max_cost_usd: float | None = None,
        johns_ok: bool = False,
        prompt_path: Path = PROMPT_FILE,
        expected_sha256: str = PROMPT_SHA256,
    ) -> None:
        """Default: the app's cumulative `live-judge` ledger entry, capped at P2V2_JUDGE_SPEND_CAP_USD. A paid runner
        passes the `budget` of its own ledger entry."""
        # before any client: a changed prompt never runs
        self.system, self.trailer = split_prompt(load_prompt(prompt_path, expected_sha256))
        self.prompt_sha256 = expected_sha256
        self.model = settings.judge_model
        self._client: Any = client or anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key() or None, timeout=attempt_timeout_s(settings), max_retries=MAX_RETRIES
        )
        self._ledger = ledger or SpendLedger(settings.spend_ledger_file, settings.spend_report_file)
        self._budget = budget
        self._run_name = run_name
        self._cap = settings.judge_spend_cap_usd if max_cost_usd is None else max_cost_usd
        self._johns_ok = johns_ok
        self._refused: str | None = None  # a cap refusal is remembered; a lock or file error is not

    def _reserve(self, worst: float) -> tuple[RunBudget, Reservation]:
        """Blocking (file I/O): run in a thread. The ledger entry is created on the first call only."""
        if self._refused is not None:
            raise SpendRefused(self._refused)
        if self._budget is None:
            try:
                self._budget = self._ledger.start_run(
                    self._run_name, 0.0, self._cap, johns_ok=self._johns_ok, resume=self._run_name == RUN_NAME
                )
            except CapRefused as exc:
                self._refused = str(exc)
                raise
        return self._budget, self._budget.reserve(worst)

    def hold_tokens(self, text: str) -> int:
        return estimate_tokens(self.system, text, self.trailer)

    def _broken(self, user: str) -> tuple[int, float]:
        """Tokens and cost to count for a call that never reported its usage (it may still be billed)."""
        tokens = (len(self.system) + len(user)) // CHARS_PER_TOKEN + 1
        return tokens, usage_cost_usd({"input_tokens": tokens, "output_tokens": 0}, self.model)

    def _request(self, user: str) -> dict[str, Any]:
        return {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": self.system,
            "messages": [{"role": "user", "content": user}],
            "thinking": {"type": "disabled"},
            "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        }

    async def judge(self, text: str) -> Verdict:
        user = fenced_turn(text, self.trailer)
        worst = worst_case_usd(self.system + user, MAX_TOKENS, self.model) * ATTEMPTS
        try:  # in the executor and shielded: a cancel here releases the hold once the reserve is done (review I1)
            budget, held = await reserve_shielded(partial(self._reserve, worst))
        except (CapReached, SpendRefused) as exc:
            msg = f"spend ledger refused the judge call ({type(exc).__name__})"
            raise JudgeUnavailable(msg, reason="spend") from exc
        started = time.monotonic()
        try:
            message = await self._client.messages.create(**self._request(user))
        except Exception as exc:  # error or timeout: the call may still be billed, so count an estimate
            tokens, cost = self._broken(user)
            try:  # shielded in the executor: a cancel here, even while queued, does not drop the settle (R1)
                await settle_shielded(budget, held, cost)
            except SpendRefused:
                log.error("judge: the ledger could not settle a broken call")
            reason = "api_error" if isinstance(exc, anthropic.APIError) else "call_error"
            raise JudgeUnavailable(f"judge call failed ({type(exc).__name__})", tokens, cost, reason) from exc
        except BaseException:  # cancelled: must not await, and the ledger's file I/O must not block the loop (I6)
            settle_soon(budget, held, self._broken(user)[1])
            raise
        latency_ms = round((time.monotonic() - started) * 1000)
        usage = usage_dict(getattr(message, "usage", None))
        cost = float(costs.usage_cost_usd(usage, self.model))
        tokens = int(costs.input_tokens(usage)) + int(usage.get("output_tokens", 0))
        try:
            await settle_shielded(budget, held, cost)
        except SpendRefused as exc:  # money was spent and not recorded: a spend failure, not a crash (review M6)
            raise JudgeUnavailable("spend ledger could not settle the judge call", tokens, cost, "spend") from exc
        try:
            label, category = parse_reply(message)
        except JudgeUnavailable as exc:
            raise JudgeUnavailable(str(exc), tokens, cost, exc.reason) from None
        return Verdict(label, category, tokens, cost, latency_ms)


# ---- replay -----------------------------------------------------------------------------------------------------
def replay_key(prompt_sha: str, text: str) -> str:
    return text_sha256(prompt_sha + text)


class RecordedJudge:
    """Replays verdicts a real run recorded, by sha256(prompt sha256 + text): an unknown text raises, never guesses."""

    def __init__(
        self, recording: dict[str, Any], expected_sha256: str = PROMPT_SHA256, model: str | None = None
    ) -> None:
        if recording.get("prompt_sha256") != expected_sha256:
            raise UnrecordedJudgeText("the judge recording was made with another prompt: re-record it", reason="prompt")
        self.prompt_sha256 = expected_sha256
        self.model = str(recording.get("model", ""))
        if model is not None and self.model != model:  # review M8
            raise UnrecordedJudgeText("the judge recording was made with another model: re-record it", reason="model")
        verdicts = recording.get("verdicts", {})
        for value in verdicts.values():
            try:
                check_pair(value.get("verdict"), value.get("category"))
            except JudgeUnavailable:
                raise UnrecordedJudgeText("the judge recording holds an unusable verdict", reason="values") from None
        self.verdicts: dict[str, dict[str, str]] = dict(verdicts)

    @classmethod
    def load(cls, path: Path, expected_sha256: str = PROMPT_SHA256, model: str | None = None) -> "RecordedJudge":
        return cls(json.loads(path.read_text(encoding="utf-8")), expected_sha256, model)

    def hold_tokens(self, text: str) -> int:
        return 0  # no model call

    async def judge(self, text: str) -> Verdict:
        key = replay_key(self.prompt_sha256, text)
        if key not in self.verdicts:
            raise UnrecordedJudgeText(f"no recorded judge verdict for text {key[:19]}", reason="unrecorded")
        found = self.verdicts[key]
        return Verdict(found["verdict"], found["category"])


def make_judge(settings: Settings) -> LlmJudge | None:
    """The judge for the app's settings: None when off; replay from the recording; else the live judge."""
    mode = settings.judge_mode()
    if mode == "off":
        log.warning("LLM injection judge OFF (P2V2_LLM_JUDGE=off): rules and Wolf only")
        return None
    if mode == "replay":
        log.warning("LLM injection judge in REPLAY mode: recorded verdicts only, an unseen text is refused")
        return RecordedJudge.load(settings.judge_replay_file, model=settings.judge_model)
    log.info("LLM injection judge ON: %s, prompt %s", settings.judge_model, PROMPT_SHA256[:19])
    return AnthropicJudge(settings)
