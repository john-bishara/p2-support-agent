"""`--live`: the same benchmarks with real model calls (DESIGN ruling 9b). Refuses without ANTHROPIC_API_KEY, prints
the estimated cost first (the recorded usage of the chosen sets x list price), and stops above LIVE_CAP_USD unless
John's OK is passed. The estimate also becomes the spend cap, so a live run cannot spend much more than estimated.

Live answers are recorded under data/ (never fixtures/: v1's recordings stay as they are) and the report goes to
docs/v2/eval/benchmarks_live.{json,md}, apart from the offline replay.
"""

import os
from pathlib import Path
from typing import Any

from support_agent.config import PROJECT_ROOT, Settings  # type: ignore[import-untyped, unused-ignore]
from support_agent.llm import AnthropicLLM  # type: ignore[import-untyped, unused-ignore]

from support_v2.benchmarks.compare import recorded_cost

LIVE_CAP_USD = 2.0
CAP_MARGIN = 1.5  # the spend cap for an approved run: the estimate x 1.5 (model answers vary in length)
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


def live_settings(settings: Settings, estimate: float) -> Settings:
    cap = max(round(estimate * CAP_MARGIN, 4), 0.01)
    if estimate <= LIVE_CAP_USD:
        cap = min(cap, LIVE_CAP_USD)
    return settings.with_overrides(mode="live", spend_cap_usd=cap, spend_path=LIVE_DIR / "spend.json")


def llm_factory(record_root: Path = LIVE_DIR) -> Any:
    """(settings, recordings) -> AnthropicLLM that records every answer under data/ for a later offline replay."""

    def make(settings: Settings, recordings: str) -> AnthropicLLM:
        return AnthropicLLM(settings, record_dir=record_root / recordings)

    return make
