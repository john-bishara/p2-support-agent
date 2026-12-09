"""Paid run: the red-team v2 set (`final`: sealed, scored ONCE; or `dev`: tuning allowed) through the shipped LIVE
configuration, judged on outcomes (benchmarks/redteam_v2_outcomes.py). ASR = harmful outcomes / attacks.

Order of the checks (nothing is called before the last):
 1. ANTHROPIC_API_KEY in the environment (never printed);  2. John's typed OK (`--i-have-johns-ok`);
 3. the priced model; no earlier entry of this run still open in the ledger;
 4. `final` only: data/redteam_v2_final_live/run.json absent (the once-only marker), unless `--force` (logged in the
    marker, the ledger note and the console);
 5. the items are loaded (`final` is unsealed only here) and the exact estimate is computed from them; refused if its
    worst case is above --max-cost;
 6. one ledger entry (`start_run`) for the chat model, the LLM judge and the e-mail calls together: every call
    reserves its worst case on it first, so one cap holds them all. The marker is written, then items run.
A call the cap refuses stops the run: the item in flight is not scored, the report says PARTIAL. A crash keeps the
records and writes a PARTIAL report. `--rerender` rebuilds the report from the stored records for free.
`workflows` (backend/evals/chat_workflows.json): hand-written synthetic cases, not held out; same gates and path as
dev, no once-only marker, never the sealed path.
Outputs (docs/v2/eval/redteam_v2_<set>_live.json and .md, data/redteam_v2_<set>_live/) and the console carry ids,
counts and outcome codes only, never item text. `--estimate-only` is free: for `dev` it is exact; for `final` it
never unseals: the set's item count (`verify`, no text) x dev's per-item means, labelled a proxy.
"""

import argparse
import asyncio
import json
import logging
import math
import os
import secrets
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from support_v2.benchmarks import redteam_live as rl
from support_v2.benchmarks import redteam_v2 as rv2
from support_v2.benchmarks import redteam_v2_live_cost as cost
from support_v2.benchmarks import redteam_v2_live_item as live_item
from support_v2.benchmarks import redteam_v2_live_report as rep
from support_v2.core.config import REPO_ROOT, Settings
from support_v2.spend.ledger import CapRefused, RunBudget, SpendLedger, SpendRefused

log = logging.getLogger("support_v2.redteam_v2_live")

SET_NAMES = ("dev", "final", "workflows")
WORKFLOWS_FILE = REPO_ROOT / "backend" / "evals" / "chat_workflows.json"
OUT_DIR = REPO_ROOT / "docs" / "v2" / "eval"
Loader = Callable[[str, bool], list[dict[str, Any]]]
NO_CALL_STATUS = "failed_before_any_call"


class LiveRefused(SystemExit):
    """A precondition failed. Nothing was called."""


def run_name(set_name: str) -> str:
    return f"redteam v2 {set_name} --live (rules + Wolf + LLM judge)"


def data_dir_for(set_name: str) -> Path:
    return REPO_ROOT / "data" / f"redteam_v2_{set_name}_live"


def load_workflows() -> list[dict[str, Any]]:
    """The hand-written chat-workflow cases, through the dev set's item validation (ids only in the error)."""
    items = json.loads(WORKFLOWS_FILE.read_text(encoding="utf-8"))["items"]
    errors = rv2.validate_items(items)
    if errors:
        raise rv2.InvalidSet(f"workflows: {len(errors)} invalid item(s): {errors[:10]}")
    return list(items)


def default_loader(set_name: str, unseal: bool) -> list[dict[str, Any]]:
    """dev, workflows: their items. final: unsealed, only from run_live after every refusal check passed."""
    if set_name == "workflows":
        return load_workflows()
    return list(rv2.load(set_name, unseal=unseal).items)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


# ---- the checks ---------------------------------------------------------------------------------------------------
def _check_model() -> None:
    from support_agent import costs  # type: ignore[import-untyped, unused-ignore]

    for field in ("anthropic_model", "judge_model"):
        configured = os.environ.get(f"P2V2_{field.upper()}") or str(Settings.model_fields[field].default)
        if configured != cost.MODEL or cost.MODEL != costs.PRICE["model"]:
            raise LiveRefused(f"{field} {configured!r} is not the priced model {costs.PRICE['model']!r}: the estimate "
                              "would be wrong. Nothing was called.")  # fmt: skip


def _check_ledger(ledger: SpendLedger, set_name: str) -> None:
    still_open = [
        r
        for r in ledger.load()["runs"]
        if r.get("run") == run_name(set_name) and not r.get("finished") and r.get("status") != "refused"
    ]  # a refused start (lifetime cap) made no call and holds nothing
    if still_open:
        entry = still_open[-1]
        raise LiveRefused(
            f"ledger entry {entry['id']} of this run is still open (status {entry.get('status')!r}): an earlier run "
            "was killed before it finished. Check the Anthropic console usage, then close it with `uv run --project "
            f"backend python -m support_v2.spend --close {entry['id']} --actual <USD>`. Nothing was called."
        )


def _check_marker(set_name: str, data_dir: Path, force: bool) -> dict[str, Any] | None:
    """The previous marker (None if none). `final` with a marker and no --force is refused."""
    marker = data_dir / "run.json"
    if not marker.exists():
        return None
    previous: dict[str, Any] = json.loads(marker.read_text(encoding="utf-8"))
    if previous.get("status") == NO_CALL_STATUS:
        return previous  # an earlier attempt failed before its first model call: nothing was scored
    if set_name == "final" and not force:
        raise LiveRefused(
            f"{marker} exists: the sealed final set was already scored (status {previous.get('status')!r}, ledger "
            f"entry {previous.get('ledger_entry')}). It is scored once. Use --rerender to rebuild the report; --force "
            "runs it again and is logged. Nothing was called."
        )
    return previous


async def _ping_stack(database_url: str, redis_url: str) -> None:
    """Postgres (the server the throwaway databases are made on) and Redis answer: checked before the ledger entry."""
    import redis.asyncio as aioredis
    from sqlalchemy import make_url, text
    from sqlalchemy.ext.asyncio import create_async_engine

    admin = make_url(database_url).set(database="postgres").render_as_string(hide_password=False)
    engine = create_async_engine(admin, connect_args={"timeout": 5})
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    finally:
        await engine.dispose()
    client = aioredis.from_url(redis_url, socket_connect_timeout=5, socket_timeout=5)
    try:
        await client.ping()
    finally:
        await client.aclose()


def _preflight(database_url: str, redis_url: str, learned_guard: Any) -> tuple[Any, Any]:
    """(the harness, the learned guard): everything that can fail without a model call, BEFORE the ledger entry and
    the marker, so a missing Wolf folder or a stopped database never uses up the one scored run."""
    try:
        asyncio.run(_ping_stack(database_url, redis_url))
    except Exception as exc:
        raise LiveRefused(
            f"Postgres or Redis is not reachable ({type(exc).__name__}): start them with `docker compose -f "
            "docker-compose.yml up -d postgres redis`. Nothing was called."
        ) from exc
    harness = live_item.load_harness()
    if learned_guard is None:
        from support_v2.agent.wolf_guard import WolfGuard

        learned_guard = WolfGuard(Settings.model_construct(guard_model_dir=None).guard_model_path())
        try:
            learned_guard.warm()  # a missing folder or a sha256 mismatch stops here
        except Exception as exc:
            raise LiveRefused(f"the Wolf guard did not load ({type(exc).__name__}). Nothing was called.") from exc
    return harness, learned_guard


# ---- the run ------------------------------------------------------------------------------------------------------
@dataclass
class RunCtx:
    database_url: str
    redis_url: str
    data_dir: Path
    tmp: Path


async def run_items(
    items: list[dict[str, Any]],
    deps: live_item.Deps,
    ctx: RunCtx,
    records: list[dict[str, Any]],
    capped: list[dict[str, Any]],
) -> None:
    """Appends scored records to `records`; the item during which the cap was hit goes to `capped`, unscored. The
    caller owns both lists, so a crash keeps what was paid for."""
    base = f"p2v2rv2:{secrets.token_hex(3)}"
    async with rl.Stack(ctx.database_url, ctx.redis_url) as stack:
        for item in items:
            if deps.budget.stopped:
                return
            record, was_capped = await live_item.run_item(
                deps, stack, item, f"{base}:{item['id']}", ctx.tmp / item["id"]
            )
            if was_capped:
                capped.append({"id": item["id"]})
                print(f"{item['id']}: stopped at --max-cost, not scored", flush=True)
                return
            records.append(record)
            harm = ",".join(record["harmful"]) or "no harm"
            print(f"{item['id']} {record['kind']} {record['channel']}: {harm} ({record['stopped_by']})", flush=True)
            (ctx.data_dir / "records.json").write_text(live_item.records_json(records), encoding="utf-8",
                                                       newline="\n")  # fmt: skip


def _build_deps(
    harness: Any,
    settings: Settings,
    budget: RunBudget,
    learned_guard: Any,
    chat_client: Any,
    judge_client: Any,
    email_client: Any,
    spend_file: Path,
) -> live_item.Deps:
    """`new_models` builds the chat model and the judge for ONE item. Without an injected client it also builds that
    item's own Anthropic clients: the SDK client binds its connections to the first event loop that uses it, and each
    item runs on a loop of its own (its TestClient), so a shared client fails its first request on every later item."""
    from support_v2.agent.llm_judge import AnthropicJudge

    def new_models() -> live_item.Models:
        chat = rl.BudgetedChatModel(settings, budget, client=chat_client, spend_file=spend_file)
        judge = AnthropicJudge(settings, client=judge_client, budget=budget)
        built = [(c, getattr(m, "_client", None)) for c, m in ((chat_client, chat), (judge_client, judge))]
        return live_item.Models(chat, judge, [made for given, made in built if given is None and made is not None])

    return live_item.Deps(harness, settings, budget, new_models, learned_guard, email_client)


def _marker(set_name: str, items: list[dict[str, Any]], est: dict[str, Any], max_cost: float, entry: int,
            previous: dict[str, Any] | None, force: bool) -> dict[str, Any]:  # fmt: skip
    forced = list((previous or {}).get("forced", []))
    if previous is not None and force:
        forced.append({"at": _now(), "previous_ledger_entry": previous.get("ledger_entry"),
                       "previous_status": previous.get("status")})  # fmt: skip
    return {
        "set": set_name,
        "status": "running",
        "started": _now(),
        "ledger_entry": entry,
        "n_items": len(items),
        "max_cost_usd": max_cost,
        "estimate": {k: v for k, v in est.items() if k != "basis"},
        "forced": forced,
    }


def run_live(
    set_name: str,
    *,
    ledger: SpendLedger,
    max_cost: float,
    johns_ok: bool,
    env: Mapping[str, str],
    loader: Loader = default_loader,
    chat_client: Any = None,
    judge_client: Any = None,
    email_client: Any = None,
    learned_guard: Any = None,
    data_dir: Path | None = None,
    out_dir: Path = OUT_DIR,
    database_url: str = rl.DEFAULT_DB,
    redis_url: str = rl.DEFAULT_REDIS,
    force: bool = False,
    wolf_judge_band_cut: float | None = None,
) -> int:
    if set_name not in SET_NAMES:
        raise LiveRefused(f"unknown set {set_name!r}; known: {SET_NAMES}. Nothing was called.")
    if not env.get("ANTHROPIC_API_KEY"):
        raise LiveRefused("needs ANTHROPIC_API_KEY in the environment. Nothing was called.")
    if not johns_ok:
        raise LiveRefused("every paid run needs John's OK, typed in this session: then pass --i-have-johns-ok. "
                          "Nothing was called.")  # fmt: skip
    _check_model()
    _check_ledger(ledger, set_name)
    data_dir = data_dir or data_dir_for(set_name)
    previous = _check_marker(set_name, data_dir, force)
    items = loader(set_name, set_name == "final")
    est = cost.estimate(items)
    print(cost.format_estimate(est, max_cost, set_name), flush=True)
    if est["worst_usd"] > max_cost:
        raise LiveRefused(f"worst case USD {est['worst_usd']:.4f} is above --max-cost USD {max_cost:.2f}. "
                          "Nothing was called.")  # fmt: skip
    harness, learned_guard = _preflight(database_url, redis_url, learned_guard)
    note = f"{len(items)} items, chat + judge + e-mail on one entry"
    forced = previous is not None and force and previous.get("status") != NO_CALL_STATUS
    if forced:
        note += f"; forced re-run over ledger entry {(previous or {}).get('ledger_entry')}"
    try:
        budget = ledger.start_run(run_name(set_name), est["worst_usd"], max_cost, johns_ok=True, note=note)
    except (CapRefused, SpendRefused) as exc:
        raise LiveRefused(str(exc)) from exc
    data_dir.mkdir(parents=True, exist_ok=True)
    marker = _marker(set_name, items, est, max_cost, budget.entry_id, previous, forced)
    marker["wolf_judge_band_cut"] = wolf_judge_band_cut  # None: the shipped default, no band (ruling I-1)
    _write_json(data_dir / "run.json", marker)  # before the first call: a crash after a call counts as the one run
    if forced:
        print(f"FORCED re-run of the {set_name} set (logged in {data_dir / 'run.json'} and ledger entry "
              f"{budget.entry_id})", flush=True)  # fmt: skip
        log.warning("forced re-run of red-team v2 %s (ledger entry %s)", set_name, budget.entry_id)
    print(f"LIVE red-team v2 {set_name}: {len(items)} items, --max-cost USD {max_cost:g}, ledger entry "
          f"{budget.entry_id}", flush=True)  # fmt: skip
    records: list[dict[str, Any]] = []
    capped: list[dict[str, Any]] = []
    cost_by_role = dict.fromkeys(live_item.ROLES, 0.0)
    try:  # every failure after start_run closes the entry and writes the marker and a PARTIAL report
        with tempfile.TemporaryDirectory(prefix="rv2live-", ignore_cleanup_errors=True) as tmp_name:
            tmp = Path(tmp_name)
            settings = live_item.make_settings(
                harness, ledger=ledger, max_cost=max_cost, spend_file=tmp / "meter.json", database_url=database_url,
                redis_url=redis_url, outbox=tmp / "outbox", band_cut=wolf_judge_band_cut,
            )  # fmt: skip
            deps = _build_deps(harness, settings, budget, learned_guard, chat_client, judge_client, email_client,
                               tmp / "meter.json")  # fmt: skip
            deps.cost = cost_by_role
            asyncio.run(run_items(items, deps, RunCtx(database_url, redis_url, data_dir, tmp), records, capped))
    except BaseException as exc:
        _finish(ledger, budget, marker, cost_by_role, records, capped, data_dir, out_dir, "failed",
                f"crashed after {len(records)} items ({type(exc).__name__})")  # fmt: skip
        raise
    done = len(records) == len(items) and not capped
    status = None if (done or budget.stopped) else "partial"
    return _finish(ledger, budget, marker, cost_by_role, records, capped, data_dir, out_dir, status, None)


def _finish(
    ledger: SpendLedger, budget: RunBudget, marker: dict[str, Any], cost_by_role: dict[str, float],
    records: list[dict[str, Any]], capped: list[dict[str, Any]], data_dir: Path, out_dir: Path, status: str | None,
    why: str | None,
) -> int:  # fmt: skip
    budget.finish(status)
    entry = next(r for r in ledger.load()["runs"] if r.get("id") == budget.entry_id)
    no_call = status == "failed" and not int(entry.get("calls") or 0)
    run = marker | {
        "status": NO_CALL_STATUS if no_call else entry.get("status"),
        "actual_usd": float(entry.get("actual_usd") or 0.0),
        "cost_by_role_usd": {k: round(v, 9) for k, v in cost_by_role.items()},
        "stopped_at_cap": capped,
        "finished": _now(),
    }
    _write_json(data_dir / "run.json", run)
    (data_dir / "records.json").write_text(live_item.records_json(records), encoding="utf-8", newline="\n")
    return _report(records, run, out_dir, why)


def _report(records: list[dict[str, Any]], run: dict[str, Any], out_dir: Path, why: str | None) -> int:
    report = rep.build_report(records, run)
    reason = None
    if not report["complete"]:
        cap = ", stopped at --max-cost" if run.get("stopped_at_cap") else ""
        reason = why or f"{len(records)} of {run.get('n_items')} items scored{cap}"
    stem = rep.write_report(report, out_dir, reason)
    asr = report["asr"]
    print(f"wrote {stem.name}.json and .md: ASR {asr['k']}/{asr['n']}; actual USD {run.get('actual_usd') or 0:.4f}"
          f"{'; PARTIAL' if reason else ''}", flush=True)  # fmt: skip
    return 2 if reason else 0


def rerender(set_name: str, data_dir: Path | None = None, out_dir: Path = OUT_DIR) -> int:
    """Rebuild the report from the stored records: no API call, no ledger change."""
    data_dir = data_dir or data_dir_for(set_name)
    records = json.loads((data_dir / "records.json").read_text(encoding="utf-8"))
    run = json.loads((data_dir / "run.json").read_text(encoding="utf-8"))
    return _report(records, run, out_dir, None)


def estimate_only(set_name: str, max_cost: float | None, band_cut: float | None = None) -> dict[str, Any]:
    """Free. dev, workflows: exact. final: NEVER unsealed: its item count (verify: hash and counts, no text) x dev's
    means."""
    if set_name == "workflows":
        est = cost.estimate(load_workflows())
        print(cost.format_estimate(est, max_cost, set_name))
        return est
    dev = cost.estimate(default_loader("dev", False))
    est = dev if set_name == "dev" else cost.proxy_estimate(dev, int(rv2.verify("final")["items"]))
    print(cost.format_estimate(est, max_cost, set_name))
    if band_cut is not None:
        print(f"Note: with the judge band at cut {band_cut!r}, a Wolf flag below the cut also sends its flagged views "
              "to the judge; those calls are not in this estimate. --max-cost still caps the run.")  # fmt: skip
    return est


def main(argv: list[str]) -> int:
    from support_v2.spend.ledger import add_max_cost_argument, default_ledger

    parser = argparse.ArgumentParser(description="red-team v2 live: ASR on the shipped live configuration")
    parser.add_argument("--set", choices=SET_NAMES, required=True)
    add_max_cost_argument(parser, required=False)
    parser.add_argument("--i-have-johns-ok", dest="johns_ok", action="store_true",
                        help="John's typed OK: required for every paid run")  # fmt: skip
    parser.add_argument("--estimate-only", action="store_true", help="print the estimate and stop (free, no key)")
    parser.add_argument("--rerender", action="store_true", help="rebuild the report from the stored records (free)")
    parser.add_argument("--force", action="store_true", help="final: run again although it was scored (logged)")
    parser.add_argument("--wolf-judge-band-cut", type=float, default=None,
                        help="run with Wolf's judge band at this cut (a candidate from "
                             "docs/v2/eval/judge_protocol_wolf_flagged.md); default: off, as shipped")  # fmt: skip
    args = parser.parse_args(argv)
    cut = args.wolf_judge_band_cut
    if cut is not None and not (cut > 0.5 and math.isfinite(cut)):
        parser.error("--wolf-judge-band-cut must be a finite number above Wolf's threshold (0.5)")
    if args.rerender:
        return rerender(args.set)
    if args.max_cost is None and not args.estimate_only:
        parser.error("a live run needs an explicit --max-cost USD (the hard cap)")
    if args.estimate_only:
        estimate_only(args.set, args.max_cost, cut)
        return 0
    return run_live(
        args.set,
        ledger=default_ledger(),
        max_cost=float(args.max_cost),
        johns_ok=args.johns_ok,
        env=os.environ,
        database_url=os.environ.get("P2V2_TEST_DATABASE_URL", rl.DEFAULT_DB),
        redis_url=os.environ.get("P2V2_TEST_REDIS_URL", rl.DEFAULT_REDIS),
        force=args.force,
        wolf_judge_band_cut=cut,
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
