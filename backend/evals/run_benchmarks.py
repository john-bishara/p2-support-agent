"""v1's ticket benchmarks through the v2 ticket graph (Task 9, DESIGN rulings 8 and 9).

Offline ($0, the default, CI): replays the answers recorded live on 2026-12-03 for held-out (30), injection (8) and
the held-out v2 set (180, 3 runs, semantic checks on), scores them with v1's functions, runs v1's own code on the same
recordings as a control, and writes docs/v2/eval/benchmarks.json + .md. Stops without writing if any recording is
stale or the v1 control no longer reproduces v1's committed numbers.
    uv run --project backend python backend/evals/run_benchmarks.py

Live (costs money; John's key; never in CI): prints the estimate first, refuses above USD 2 without John's OK.
    uv run --project backend python backend/evals/run_benchmarks.py --live [--sets heldout,injection,heldout_v2]
        [--i-have-johns-ok]
"""

import argparse
import sys
import time

from support_agent.config import FIXTURE_REFERENCE_DATE, PROJECT_ROOT, Settings, load_settings

from support_v2.benchmarks import live, suite
from support_v2.benchmarks.report import write_outputs
from support_v2.benchmarks.run import HELDOUT, HELDOUT_V2, INJECTION

OUT = PROJECT_ROOT / "docs" / "v2" / "eval"
ALL_SETS = (HELDOUT, INJECTION, HELDOUT_V2)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true", help="call the model (costs money; needs ANTHROPIC_API_KEY)")
    parser.add_argument("--sets", default=",".join(ALL_SETS), help="comma-separated: " + ", ".join(ALL_SETS))
    parser.add_argument(
        "--i-have-johns-ok", dest="johns_ok", action="store_true", help="allow a live run estimated above USD 2"
    )
    args = parser.parse_args(argv)
    sets = tuple(s for s in args.sets.split(",") if s)
    if unknown := [s for s in sets if s not in ALL_SETS]:
        parser.error(f"unknown set(s) {unknown}; choose from {ALL_SETS}")
    base = load_settings()
    settings = base.with_overrides(reference_date=FIXTURE_REFERENCE_DATE, mode="offline")  # fixtures' "today"
    started = time.perf_counter()
    if args.live:
        return _live(settings, sets, args.johns_ok)
    report = suite.full_report(settings, sets)
    if problems := suite.problems(report):
        print("NOT written: " + "; ".join(problems), file=sys.stderr)
        return 1
    stem = "benchmarks" if sets == ALL_SETS else "benchmarks_partial"
    write_outputs(report, OUT, stem)
    print(f"wrote docs/v2/eval/{stem}.json and .md in {time.perf_counter() - started:.0f} s")
    return 0


def _live(settings: Settings, sets: tuple[str, ...], johns_ok: bool) -> int:
    estimate = live.check_live_allowed(settings, list(sets), johns_ok)
    s = live.live_settings(settings, estimate)
    (live.LIVE_DIR / "spend.json").unlink(missing_ok=True)  # one budget per live run
    print(f"LIVE run, spend cap USD {s.spend_cap_usd:g}; answers recorded under {live.LIVE_DIR}.")
    report = suite.full_report(s, sets, llm_factory=live.llm_factory())
    write_outputs(report, OUT, "benchmarks_live")
    print("wrote docs/v2/eval/benchmarks_live.json and .md")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
