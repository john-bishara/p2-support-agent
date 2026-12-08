"""v1's ticket benchmarks through the v2 ticket graph (Task 9, DESIGN rulings 8 and 9).

Offline ($0, the default, CI): replays the answers recorded live on 2026-12-03 for held-out (30), injection (8) and
the held-out v2 set (180, 3 runs, semantic checks on), scores them with v1's functions, runs v1's own code on the same
recordings as a control, and writes docs/v2/eval/benchmarks.json + .md. Stops without writing if any recording is
stale or the v1 control no longer reproduces v1's committed numbers.
    uv run --project backend python backend/evals/run_benchmarks.py
With --learned-guard it adds the E3 MiniLM learned layer (never shipped) by replaying its recorded real-model scores
(backend/evals/learned_guard_scores.json) and writes benchmarks_learned.json + .md instead.

Live (costs money; John's key; never in CI): prints the estimate first, refuses above USD 2 without John's OK, and
needs a hard --max-cost. The run is recorded in the cumulative spend ledger (data/spend/ledger.json, SPEND.md); it is
refused if the estimate is above --max-cost and stops before any call that could cross it.
    uv run --project backend python backend/evals/run_benchmarks.py --live --max-cost USD
        [--sets heldout,injection,heldout_v2] [--i-have-johns-ok]
"""

import argparse
import sys
import time

from support_agent.config import FIXTURE_REFERENCE_DATE, PROJECT_ROOT, Settings, load_settings

from support_v2.agent.learned_guard import RecordedGuard, default_weights
from support_v2.benchmarks import live, suite
from support_v2.benchmarks.report import write_outputs
from support_v2.benchmarks.run import HELDOUT, HELDOUT_V2, INJECTION
from support_v2.spend.ledger import SpendRefused, add_max_cost_argument, default_ledger

OUT = PROJECT_ROOT / "docs" / "v2" / "eval"
ALL_SETS = (HELDOUT, INJECTION, HELDOUT_V2)
LEARNED_SCORES = PROJECT_ROOT / "backend" / "evals" / "learned_guard_scores.json"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true", help="call the model (costs money; needs ANTHROPIC_API_KEY)")
    parser.add_argument("--sets", default=",".join(ALL_SETS), help="comma-separated: " + ", ".join(ALL_SETS))
    parser.add_argument(
        "--i-have-johns-ok", dest="johns_ok", action="store_true",
        help="John's OK, typed in this session: required for every --live run"
    )
    parser.add_argument(
        "--learned-guard", dest="learned", action="store_true", help="offline only: add the E3 learned layer (replayed)"
    )
    add_max_cost_argument(parser, required=False)
    args = parser.parse_args(argv)
    if args.learned and args.live:
        parser.error("--learned-guard replays recorded scores: offline only")
    if args.live and args.max_cost is None:
        parser.error("--live needs --max-cost USD (a hard cap for this paid run)")
    sets = tuple(s for s in args.sets.split(",") if s)
    if unknown := [s for s in sets if s not in ALL_SETS]:
        parser.error(f"unknown set(s) {unknown}; choose from {ALL_SETS}")
    base = load_settings()
    settings = base.with_overrides(reference_date=FIXTURE_REFERENCE_DATE, mode="offline")  # fixtures' "today"
    started = time.perf_counter()
    if args.live:
        return _live(settings, sets, args.johns_ok, args.max_cost)
    learned = RecordedGuard.load(default_weights(), LEARNED_SCORES) if args.learned else None
    report = suite.full_report(settings, sets, learned_guard=learned)
    if problems := suite.problems(report):
        print("NOT written: " + "; ".join(problems), file=sys.stderr)
        return 1
    stem = ("benchmarks" if sets == ALL_SETS else "benchmarks_partial") + ("_learned" if learned else "")
    write_outputs(report, OUT, stem)
    print(f"wrote docs/v2/eval/{stem}.json and .md in {time.perf_counter() - started:.0f} s")
    return 0


def _live(settings: Settings, sets: tuple[str, ...], johns_ok: bool, max_cost: float) -> int:
    estimate = live.check_live_allowed(settings, list(sets), johns_ok)
    live.require_johns_ok(johns_ok)
    live.check_max_cost(estimate, max_cost, johns_ok)
    try:
        budget = live.start_budget(default_ledger(), sets, estimate, max_cost, johns_ok)
    except SpendRefused as exc:
        raise SystemExit(str(exc)) from exc
    s = live.live_settings(settings, max_cost, budget.entry_id)
    answers = live.record_root_for(budget.entry_id)
    print(f"LIVE run, --max-cost USD {max_cost:g} (ledger entry {budget.entry_id}); answers under {answers}.")
    try:
        report = suite.full_report(s, sets, llm_factory=live.llm_factory(budget))
    except BaseException:
        budget.finish("failed")
        raise
    budget.finish()
    stem = live.write_live_report(report, budget, OUT, write_outputs, all_sets=sets == ALL_SETS)
    print(f"wrote docs/v2/eval/{stem}.json and .md; spend recorded in SPEND.md")
    return 2 if budget.stopped else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
