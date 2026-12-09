"""`--live`: the same benchmarks with real model calls (DESIGN ruling 9b). Prints the estimated cost first (the
recorded usage of the chosen sets x list price), refuses without ANTHROPIC_API_KEY, and refuses an estimate or a
`--max-cost` above LIVE_CAP_USD unless John's OK is passed. The run then opens an entry in the cumulative spend ledger
(`support_v2.spend`): refused if the estimate is above `--max-cost`, and every call reserves its worst case first, so
no call is made that could cross `--max-cost` (PLAN-EXT E1; fixes T9 review M7a).

Live answers are recorded under data/v2_benchmarks_live/entry-<n>/ (never fixtures/: v1's recordings stay as they
are) and the report goes to docs/v2/eval/benchmarks_live.{json,md} (benchmarks_live_partial for some sets), apart
from the offline replay.
"""

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from support_agent.config import PROJECT_ROOT, Settings  # type: ignore[import-untyped, unused-ignore]
from support_agent.llm import Answer, AnthropicLLM  # type: ignore[import-untyped, unused-ignore]

from support_v2.benchmarks.compare import recorded_cost
from support_v2.spend.ledger import CapReached, RunBudget, SpendLedger, usage_cost_usd, worst_case_usd

LIVE_CAP_USD = 2.0
V1_MAX_TOKENS = 2000  # AnthropicLLM's default max_tokens: the output part of each call's worst case
LIVE_DIR = PROJECT_ROOT / "data" / "v2_benchmarks_live"


def estimate_usd(settings: Settings, sets: list[str]) -> float:
    return round(float(sum(recorded_cost(settings, name)["usd_total"] for name in sets)), 4)


def check_live_allowed(settings: Settings, sets: list[str], johns_ok: bool, estimate: float | None = None) -> float:
    """The estimated cost if a live run may start; SystemExit otherwise. Never prints the key."""
    est = estimate_usd(settings, sets) if estimate is None else estimate
    print(f"Estimated live cost for {', '.join(sets)}: USD {est:.4f} (recorded 2026-12-03 usage x list price).")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("--live needs ANTHROPIC_API_KEY in the environment; nothing was called.")
    if est > LIVE_CAP_USD and not johns_ok:
        raise SystemExit(
            f"Estimate USD {est:.4f} is above USD {LIVE_CAP_USD:.2f}: ask John, then pass "
            "--i-have-johns-ok. Nothing was called."
        )
    return est


def require_johns_ok(johns_ok: bool) -> None:
    """PLAN-EXT: every paid run needs John's typed OK, whatever its size (review M7)."""
    if not johns_ok:
        raise SystemExit("Every --live run needs John's OK, typed in this session: then pass --i-have-johns-ok. "
                         "Nothing was called.")


PARTIAL_BANNER = (
    "> **PARTIAL: this live run stopped at --max-cost (ledger entry {entry}).** Calls after the stop were not made"
    " and\n"
    "> show up as hand-offs / no AI output. These numbers are NOT a complete live result.\n\n"
)


def write_live_report(
    report: dict[str, Any],
    budget: RunBudget,
    out_dir: Path,
    writer: Callable[[dict[str, Any], Path, str], Any],
    all_sets: bool = True,
) -> str:
    """Write the live report. A run of only some sets (`--sets`) goes to `benchmarks_live_partial.*`, so it never
    overwrites a full live report (T9 review M7c). A run stopped at --max-cost gets `_PARTIAL` and a banner on top,
    so partial results never look complete (review I4). Returns the stem written."""
    base = "benchmarks_live" if all_sets else "benchmarks_live_partial"
    if not budget.stopped:
        writer(report, out_dir, base)
        return base
    stem = f"{base}_PARTIAL"
    report["stopped_at_cap"] = {"ledger_entry": budget.entry_id, "max_cost_usd": budget.max_cost_usd}
    writer(report, out_dir, stem)
    md = out_dir / f"{stem}.md"
    body = md.read_text(encoding="utf-8") if md.exists() else ""
    md.write_text(PARTIAL_BANNER.format(entry=budget.entry_id) + body, encoding="utf-8", newline="\n")
    return stem


def check_max_cost(estimate: float, max_cost: float, johns_ok: bool) -> None:
    """A cap above USD 2 needs John's OK, like an estimate above USD 2 (the cap is what the run may spend)."""
    if max_cost > LIVE_CAP_USD and not johns_ok:
        raise SystemExit(
            f"--max-cost USD {max_cost:.2f} is above USD {LIVE_CAP_USD:.2f}: ask John, then pass --i-have-johns-ok. "
            "Nothing was called."
        )


def start_budget(
    ledger: SpendLedger, sets: tuple[str, ...], estimate: float, max_cost: float, johns_ok: bool
) -> RunBudget:
    """Opens this run's ledger entry; SpendRefused (recorded) if the estimate is above --max-cost or the lifetime cap
    would be crossed."""
    return ledger.start_run(f"benchmarks --live ({', '.join(sets)})", estimate, max_cost, johns_ok)


def live_settings(settings: Settings, max_cost: float, entry_id: int) -> Settings:
    """v1's own SpendMeter stays on as a backstop, capped at --max-cost, in a file of its own per run (never reused,
    so no delete is needed; the ledger holds the cumulative total)."""
    return settings.with_overrides(mode="live", spend_cap_usd=max_cost, spend_path=LIVE_DIR / f"spend-{entry_id}.json")


class BudgetedLLM:
    """v1's live client with the run budget in front: each call reserves its worst case (`worst_case_usd`: one input
    token per UTF-8 byte of the prompt, an upper bound, plus max_tokens of output) and settles the measured cost. A
    call that could cross --max-cost is not made; it returns an empty answer, which v1 treats as "no model output"
    (fails closed)."""

    mode = "live"

    def __init__(self, inner: Any, budget: RunBudget, model: str, max_tokens: int = V1_MAX_TOKENS) -> None:
        self._inner = inner
        self._budget = budget
        self._model = model
        self._max_tokens = max_tokens

    def _call(self, kind: str, message_id: str, prompt: str) -> Answer:
        worst = worst_case_usd(prompt, self._max_tokens, self._model)
        try:
            held = self._budget.reserve(worst)
        except CapReached:
            return Answer("", f"none: run --max-cost (USD {self._budget.max_cost_usd:g}) reached, no model call made")
        try:
            if kind in ("classify", "draft", "kb_answer"):
                answer = getattr(self._inner, kind)(message_id, prompt)
            else:
                answer = self._inner.ask(kind, message_id, prompt)
        except BaseException:
            self._budget.settle(held, worst)  # unknown outcome: charge the worst case
            raise
        self._budget.settle(held, _actual_usd(answer, worst, self._model))
        return answer  # type: ignore[no-any-return, unused-ignore]  # v1's Answer, untyped under some mypy configs

    def classify(self, message_id: str, prompt: str) -> Answer:
        return self._call("classify", message_id, prompt)

    def draft(self, message_id: str, prompt: str) -> Answer:
        return self._call("draft", message_id, prompt)

    def kb_answer(self, question_id: str, prompt: str) -> Answer:
        return self._call("kb_answer", question_id, prompt)

    def ask(self, kind: str, message_id: str, prompt: str) -> Answer:
        return self._call(kind, message_id, prompt)


def _actual_usd(answer: Any, worst: float, model: str) -> float:
    usage = getattr(answer, "usage", None) or {}
    if usage:
        return usage_cost_usd(usage, model)
    if "spend cap" in str(getattr(answer, "source", "")):
        return 0.0  # v1's own meter refused before calling
    return worst  # an error after the request may still be billed: never under-count


def record_root_for(entry_id: int) -> Path:
    """Each live run records into a directory of its own (its ledger entry), so a later offline replay of that run
    never mixes in answers from an earlier one (T9 review M7b). Nothing is deleted."""
    return LIVE_DIR / f"entry-{entry_id}"


def llm_factory(budget: RunBudget, record_root: Path | None = None) -> Any:
    """(settings, recordings) -> v1 AnthropicLLM behind the run budget; every answer is recorded under
    data/v2_benchmarks_live/entry-<ledger entry>/ for a later offline replay."""
    root = record_root or record_root_for(budget.entry_id)

    def make(settings: Settings, recordings: str) -> BudgetedLLM:
        inner = AnthropicLLM(settings, record_dir=root / recordings, max_tokens=V1_MAX_TOKENS)
        return BudgetedLLM(inner, budget, str(settings.live_model))

    return make
