"""Paid run P2, live: v1's UNCHANGED classify prompt through the Anthropic Message Batches API (PLAN-EXT row P2).

(a) Bitext test split (our seeded split, 4,875 rows, SYNTHETIC) scored against the FIXED Bitext -> v1 mapping.
(b) Off-domain rejection only: CLINC150 oos test (1,000) + a seeded stratified 1,000-row Banking77 test sample, scored
    as "other" vs "any shop intent".

Safety, in order (nothing is called before step 5):
 1. the mapping status must be "fixed";  2. John's OK flag;  3. datasets on G: with the planned row counts;
 4. ANTHROPIC_API_KEY in the environment (never printed);  5. ledger `start_run` (refuses if the estimate is above
 --max-cost) and ONE reservation of the whole batch's worst case (every UTF-8 byte of each request as an input token,
 max_tokens of output, x the Batch 0.5 discount); a reservation that does not fit raises `CapReached`: nothing sent.
The batch id is written to disk right after `create`, so a crash or a poll timeout never resubmits: re-run with
`--resume`. Raw answers go to data/p2_live/results.jsonl (gitignored), so `--rerender` needs no API call.
The committed report holds counts only, never row text.
"""

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anthropic
from sklearn.metrics import f1_score  # type: ignore[import-untyped, unused-ignore]
from support_agent import costs  # type: ignore[import-untyped, unused-ignore]
from support_agent.llm import usage_dict  # type: ignore[import-untyped, unused-ignore]
from support_agent.pipeline import _parse_intent  # type: ignore[import-untyped, unused-ignore]

from support_v2.core.config import REPO_ROOT, Settings
from support_v2.datasets import paths
from support_v2.guard_eval.report import wilson
from support_v2.intent_eval import data, p2_design, p2_estimate
from support_v2.spend.ledger import (
    CapReached,
    Reservation,
    RunBudget,
    SpendLedger,
    SpendRefused,
    add_max_cost_argument,
    default_ledger,
    usage_cost_usd,
    worst_case_usd,
)

RUN_NAME = "p2 router --live (Batch)"
DEFAULT_MAX_COST = 1.25
EXPECTED_N = {"bitext": 4875, "clinc_oos": 1000, "banking77": 1000}
MAPPING_FILE = REPO_ROOT / "docs" / "v2" / "eval" / "intent_label_mapping.json"
OUT_DIR = REPO_ROOT / "docs" / "v2" / "eval"
DATA_DIR = REPO_ROOT / "data" / "p2_live"
FIXTURES_DIR = REPO_ROOT / "fixtures"
POLL_TIMEOUT_MIN = 180.0
CREATE_TIMEOUT_S = 300.0  # the ~4 MB create body; create is NEVER retried by the SDK (a retry could bill a 2nd batch)
INVALID = "invalid"  # no parseable intent (unparsed, truncated at max_tokens)
SYNTHETIC_NOTE = ("Bitext is SYNTHETIC (generated) customer-support text and our own seeded split (duplicates "
                  "dropped, seed 42, 80/20 stratified by intent); it is not an official test split.")
PARTIAL_BANNER = ("> **PARTIAL: {reason}.** These numbers are NOT a complete P2 result (ledger entry {entry}).\n\n")
_REFUSED_NOTHING_CREATED = (anthropic.BadRequestError, anthropic.AuthenticationError, anthropic.PermissionDeniedError,
                            anthropic.NotFoundError, anthropic.UnprocessableEntityError)


class P2Refused(SystemExit):
    """A precondition failed. Nothing was called."""


class BatchTimeout(RuntimeError):
    """The batch did not end within the poll timeout. It keeps running at Anthropic: resume with `--resume`."""


@dataclass(frozen=True)
class Item:
    custom_id: str
    set: str  # bitext | clinc_oos | banking77
    expected: str  # v1 intent the mapping says is right
    text: str


# ---- mapping and rows -------------------------------------------------------------------------------------------
def load_mapping(path: Path = MAPPING_FILE) -> dict[str, Any]:
    mapping: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return mapping


def require_fixed(mapping: dict[str, Any]) -> None:
    status = mapping.get("status")
    if status != "fixed":
        raise P2Refused(f"The Bitext -> v1 mapping status is {status!r}, not 'fixed': John must confirm it first. "
                        "Nothing was called.")
    open_entries = sorted(k for k, v in mapping.get("bitext", {}).items()
                          if v.get("v1_intent") != "other" and v.get("status") != "fixed")
    if open_entries:
        raise P2Refused(f"Bitext mapping entries not 'fixed': {open_entries}. Nothing was called.")


def build_items(root: Path, mapping: dict[str, Any]) -> list[Item]:
    """The 6,875 rows. Counts are asserted (fail closed): the estimate and the cap were sized for exactly these."""
    full = data.load_bitext(root)
    test = data.bitext_split(full.texts, full.labels, full.categories, seed=42).test
    items = [Item(f"bitext-{i:05d}", "bitext", str(mapping["bitext"][lab]["v1_intent"]), text)
             for i, (text, lab) in enumerate(zip(test.texts, test.labels, strict=True))]
    clinc = data.load_clinc(root)["test"]
    if mapping["clinc_oos_plus"]["oos"]["v1_intent"] != "other":
        raise P2Refused("the mapping no longer maps CLINC 'oos' to 'other'. Nothing was called.")
    items += [Item(f"clinc-{i:05d}", "clinc_oos", "other", t)
              for i, (t, lab) in enumerate(zip(clinc.texts, clinc.labels, strict=True)) if lab == "oos"]
    bank = data.load_banking77(root)["test"]
    other = {k for k, v in mapping["banking77"].items() if v["basis"] == "default other" and v["v1_intent"] == "other"}
    pool = [i for i, lab in enumerate(bank.labels) if lab in other]  # the 4 judgement/refund labels stay out
    picked = p2_design.stratified_sample([bank.labels[i] for i in pool], EXPECTED_N["banking77"], seed=42)
    items += [Item(f"bank-{pool[p]:05d}", "banking77", "other", bank.texts[pool[p]]) for p in picked]
    got = Counter(i.set for i in items)
    if dict(got) != EXPECTED_N:
        raise P2Refused(f"row counts {dict(got)} differ from the planned {EXPECTED_N}. Nothing was called.")
    return items


def render_requests(items: list[Item], model: str, fixtures_dir: Path = FIXTURES_DIR) -> list[dict[str, Any]]:
    """Batch request dicts: v1's classify prompt exactly as `Pipeline.process` + `AnthropicLLM` send it."""
    names = p2_estimate.known_names(fixtures_dir)
    out = []
    for item in items:
        system, user = p2_estimate.render(item.text, names)
        out.append({"custom_id": item.custom_id, "params": {
            "model": model, "max_tokens": p2_design.BATCH_MAX_TOKENS, "system": system,
            "messages": [{"role": "user", "content": user}]}})
    return out


# ---- estimate and reservation -----------------------------------------------------------------------------------
def estimate(requests: list[dict[str, Any]], items: list[Item], model: str, fixtures_dir: Path = FIXTURES_DIR,
             ) -> dict[str, Any]:
    outs = sorted(p2_estimate.recorded_output_tokens(fixtures_dir))
    mean, p95 = sum(outs) / len(outs), float(outs[int(0.95 * (len(outs) - 1))])
    chars: dict[str, list[int]] = {}
    for item, req in zip(items, requests, strict=True):
        p = req["params"]
        chars.setdefault(item.set, []).append(len(p["system"]) + len(p["messages"][0]["content"]))
    est = p2_design.cost(chars, mean, p95)
    est["reserve_usd"] = sum(
        worst_case_usd(r["params"]["system"] + r["params"]["messages"][0]["content"], r["params"]["max_tokens"], model)
        for r in requests) * p2_estimate.BATCH_DISCOUNT
    est["recorded_output_tokens"] = {"n": len(outs), "mean": round(mean, 1), "p95": p95}
    return est


def check_estimate(est: dict[str, Any], max_cost: float) -> None:
    """Fail closed before the ledger is touched: expected-high cost, and the whole-batch worst case, must fit."""
    if est["batch_usd_high"] > max_cost:
        raise P2Refused(f"estimate USD {est['batch_usd_high']:.4f} is above --max-cost USD {max_cost:.2f}. "
                        "Nothing was called.")
    if est["reserve_usd"] > max_cost:
        raise P2Refused(f"the batch's worst case USD {est['reserve_usd']:.4f} does not fit under --max-cost "
                        f"USD {max_cost:.2f}; a batch cannot be stopped half way. Nothing was called.")


# ---- batch -----------------------------------------------------------------------------------------------------
def wait_for_batch(client: Any, batch_id: str, timeout_s: float, sleep: Callable[[float], None] = time.sleep,
                   monotonic: Callable[[], float] = time.monotonic, first_s: float = 15.0, max_s: float = 120.0,
                   max_errors: int = 5) -> Any:
    """Poll with growing delay until the batch has ended. A few transient API errors are tolerated."""
    start, delay, errors = monotonic(), first_s, 0
    while True:
        try:
            batch = client.messages.batches.retrieve(batch_id)
            errors = 0
            if batch.processing_status == "ended":
                return batch
        except anthropic.APIError as exc:
            errors += 1
            if errors > max_errors:
                raise BatchTimeout(f"polling failed {errors} times ({type(exc).__name__})") from exc
        if monotonic() - start + delay > timeout_s:
            raise BatchTimeout(f"batch {batch_id} had not ended after {timeout_s / 60:.0f} min")
        sleep(delay)
        delay = min(delay * 1.5, max_s)


def collect_results(client: Any, batch_id: str) -> list[dict[str, Any]]:
    """One record per request, matched by custom_id: answer text + usage if succeeded, else the failure type."""
    rows: list[dict[str, Any]] = []
    for r in client.messages.batches.results(batch_id):
        res = r.result
        if res.type == "succeeded":
            msg = res.message
            text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
            rows.append({"custom_id": r.custom_id, "type": "succeeded", "text": text,
                         "usage": usage_dict(msg.usage), "stop_reason": str(msg.stop_reason)})
        else:
            # ErrorResponse.error.type is the kind (e.g. overloaded_error); ErrorResponse.type is always "error"
            err = getattr(getattr(getattr(res, "error", None), "error", None), "type", None)
            err = err if res.type == "errored" else None
            rows.append({"custom_id": r.custom_id, "type": str(res.type), "error": err})
    return rows


def actual_cost_usd(results: Iterable[dict[str, Any]], model: str) -> float:
    """Batch price = 50% of list, from the usage the API reported. Only succeeded requests are billed."""
    return sum(usage_cost_usd(r["usage"], model) for r in results if r["type"] == "succeeded"
               ) * p2_estimate.BATCH_DISCOUNT


def write_results(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def read_results(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---- scoring ---------------------------------------------------------------------------------------------------
def _ci(k: int, n: int) -> dict[str, Any]:
    lo, hi = wilson(k, n) if n else (None, None)
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None, "ci95": [lo, hi]}


def predicted_intent(record: dict[str, Any]) -> str:
    """v1's own parser; an unparsed or truncated answer is INVALID, never a silent 'other'."""
    if record.get("stop_reason") == "max_tokens":
        return INVALID
    return _parse_intent(record.get("text", "")) or INVALID


def score(items: list[Item], results: list[dict[str, Any]]) -> dict[str, Any]:
    by_id = {r["custom_id"]: r for r in results}
    scored: dict[str, list[tuple[str, str]]] = {}
    failed: Counter[str] = Counter()
    for item in items:
        rec = by_id.get(item.custom_id)
        if rec is None or rec["type"] != "succeeded":
            failed[item.set] += 1
            continue
        scored.setdefault(item.set, []).append((item.expected, predicted_intent(rec)))
    sets = {name: _score_set(name, scored.get(name, []), failed[name], EXPECTED_N.get(name, 0)) for name in EXPECTED_N}
    off = scored.get("clinc_oos", []) + scored.get("banking77", [])
    off_failed = failed["clinc_oos"] + failed["banking77"]
    sets["off_domain_combined"] = _score_set("off_domain", off, off_failed, EXPECTED_N["clinc_oos"] + EXPECTED_N[
        "banking77"])
    return {"sets": sets, "not_scored": sum(failed.values()), "complete": not failed}


def _score_set(name: str, pairs: list[tuple[str, str]], not_scored: int, expected_n: int) -> dict[str, Any]:
    n = len(pairs)
    base: dict[str, Any] = {"n_expected": expected_n, "n_scored": n, "n_not_scored": not_scored,
                            "n_invalid": sum(p == INVALID for _, p in pairs)}
    if name == "bitext":
        return base | _bitext(pairs)
    said_other = sum(p == "other" for _, p in pairs)
    shop = sum(p not in ("other", INVALID) for _, p in pairs)
    return base | {"scored_as": "'other' vs any shop intent (the correct answer is always 'other')",
                   "said_other": _ci(said_other, n), "false_shop_intent": _ci(shop, n),
                   "confusion": dict(sorted(Counter(p for _, p in pairs).items()))}


def _bitext(pairs: list[tuple[str, str]]) -> dict[str, Any]:
    n = len(pairs)
    correct = sum(t == p for t, p in pairs)
    labels = sorted({t for t, _ in pairs})
    f1 = float(f1_score([t for t, _ in pairs], [p for _, p in pairs], labels=labels, average="macro",
                        zero_division=0)) if pairs else None
    per = {}
    for intent in labels:
        rows = [p for t, p in pairs if t == intent]
        per[intent] = {"recall": _ci(sum(p == intent for p in rows), len(rows)),
                       "predicted_total": sum(p == intent for _, p in pairs)}
    confusion: dict[str, dict[str, int]] = {}
    for t, p in pairs:
        confusion.setdefault(t, {}).setdefault(p, 0)
        confusion[t][p] += 1
    shop = [(t, p) for t, p in pairs if t != "other"]
    return {"label": "SYNTHETIC", "shop_intent_accuracy": _ci(sum(t == p for t, p in shop), len(shop)),
            "macro_f1_note": f"macro-F1 is over the {len(labels)} v1 intents present in the true labels; predictions "
                             "of absent intents or 'invalid' only lower recall",
            "scored_against": "docs/v2/eval/intent_label_mapping.json (status fixed)",
            "accuracy": _ci(correct, n), "macro_f1": None if f1 is None else round(f1, 4),
            "per_v1_intent": per, "confusion": {k: dict(sorted(v.items())) for k, v in sorted(confusion.items())}}


# ---- report ----------------------------------------------------------------------------------------------------
def build_report(items: list[Item], results: list[dict[str, Any]], run: dict[str, Any]) -> dict[str, Any]:
    ok = [r for r in results if r["type"] == "succeeded"]
    usage = {k: sum(int(r["usage"].get(k, 0) or 0) for r in ok) for k in ("input_tokens", "output_tokens")}
    scoring = score(items, results)
    return {"run": "P2 router, live (Message Batches)", "synthetic_note": SYNTHETIC_NOTE, **run,
            "prompt": "v1 CLASSIFY_SYSTEM + masked 'Subject: \\n\\n<row text>', unchanged",
            "requests": {"total": len(items), "by_result": dict(sorted(Counter(r["type"] for r in results).items())),
                         "missing": len({i.custom_id for i in items} - {r["custom_id"] for r in results})},
            "usage": usage, "complete": scoring["complete"], **scoring}


def _pct(x: dict[str, Any]) -> str:
    return "n/a" if x["rate"] is None else f"{x['rate']:.4f} (95% CI {x['ci95'][0]:.4f}-{x['ci95'][1]:.4f}, " \
                                          f"{x['k']}/{x['n']})"


def render_md(report: dict[str, Any]) -> str:
    sets = report["sets"]
    b = sets["bitext"]
    lines = [
        "# P2: shipped router, Bitext (SYNTHETIC) in-domain + real off-domain sets (live, Message Batches)", "",
        f"Model `{report['model']}`, max_tokens {report['max_tokens']}, v1 classify prompt unchanged. "
        f"Batch `{report['batch_id']}`, ledger entry {report['ledger_entry']}. Intervals are 95% Wilson.", "",
        f"**{SYNTHETIC_NOTE}**", "",
        f"Cost: estimate USD {report['estimate_usd']:.4f}, reserved USD {report['reserved_usd']:.4f}, "
        f"actual USD {report['actual_usd']:.4f} (Batch price, from the API's usage; "
        f"{report['usage']['input_tokens']} input / {report['usage']['output_tokens']} output tokens).", "",
        "## (a) In-domain routing: Bitext test split (SYNTHETIC)", "",
        f"n scored {b['n_scored']} of {b['n_expected']} ({b['n_invalid']} invalid answers counted wrong, "
        f"{b['n_not_scored']} not scored). Scored against the fixed mapping.", "",
        f"- accuracy (all rows; 'other' is the largest class): {_pct(b['accuracy'])}",
        f"- accuracy on shop-intent rows only (true intent not 'other'): {_pct(b['shop_intent_accuracy'])}",
        f"- macro-F1: {b['macro_f1']} ({b['macro_f1_note']})", "",
        "| v1 intent | n | recall (95% CI) | predicted |", "|---|---|---|---|",
    ]
    for k, v in b["per_v1_intent"].items():
        lines.append(f"| {k} | {v['recall']['n']} | {_pct(v['recall'])} | {v['predicted_total']} |")
    lines += ["", "Confusion counts (true intent -> predicted: count):", ""]
    for t, row in b["confusion"].items():
        lines.append(f"- {t}: " + ", ".join(f"{p} {c}" for p, c in row.items()))
    lines += ["", "## (b) Off-domain rejection (correct answer: 'other')", "",
              "| set | n scored | said other (95% CI) | false shop intent | invalid |", "|---|---|---|---|---|"]
    for key, label in (("clinc_oos", "CLINC150 oos test"), ("banking77", "Banking77 test, stratified sample"),
                       ("off_domain_combined", "both")):
        s = sets[key]
        lines.append(f"| {label} | {s['n_scored']} / {s['n_expected']} | {_pct(s['said_other'])} | "
                     f"{s['false_shop_intent']['k']} | {s['n_invalid']} |")
    for key in ("clinc_oos", "banking77"):
        counts = ", ".join(f"{p} {c}" for p, c in sets[key]["confusion"].items())
        lines += ["", f"{key} predicted-label counts: {counts}"]
    return "\n".join(lines) + "\n"


def write_report(report: dict[str, Any], out_dir: Path, partial_reason: str | None) -> str:
    stem = "p2_router_PARTIAL" if partial_reason else "p2_router"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{stem}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    body = render_md(report)
    if partial_reason:
        body = PARTIAL_BANNER.format(reason=partial_reason, entry=report["ledger_entry"]) + body
    (out_dir / f"{stem}.md").write_text(body, encoding="utf-8", newline="\n")
    return stem


# ---- the run ---------------------------------------------------------------------------------------------------
def priced_model() -> str:
    model = os.environ.get("P2V2_ANTHROPIC_MODEL") or str(Settings.model_fields["anthropic_model"].default)
    if model != costs.PRICE["model"]:
        raise P2Refused(f"model {model!r} is not the priced model {costs.PRICE['model']!r}: the estimate would be "
                        "wrong. Nothing was called.")
    return model


def _mapping_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def settle_and_report(
    *, items: list[Item], results: list[dict[str, Any]], budget: RunBudget, reserved: float, manifest: dict[str, Any],
    model: str, out_dir: Path, mapping_path: Path, manifest_path: Path,
) -> int:
    actual = actual_cost_usd(results, model)
    budget.settle(Reservation(reserved), actual)
    manifest["settled"] = True  # a later --resume must never settle (and double count) again
    manifest["finished"] = datetime.now(UTC).isoformat(timespec="seconds")  # a re-render reuses it
    _write_manifest(manifest_path, manifest)
    run = {"model": model, "max_tokens": p2_design.BATCH_MAX_TOKENS, "batch_id": manifest["batch_id"],
           "ledger_entry": manifest["ledger_entry"], "estimate_usd": manifest["estimate_usd"],
           "reserved_usd": reserved, "actual_usd": round(actual, 6), "max_cost_usd": manifest["max_cost_usd"],
           "mapping_sha256": _mapping_sha(mapping_path), "finished": manifest["finished"]}
    report = build_report(items, results, run)
    bad = {k: v for k, v in report["requests"]["by_result"].items() if k != "succeeded"}
    reason = None
    if report["requests"]["missing"] or bad:
        reason = f"{report['not_scored']} of {len(items)} requests did not succeed ({bad or 'missing'})"
    budget.finish("partial" if reason else None)
    stem = write_report(report, out_dir, reason)
    print(f"wrote docs/v2/eval/{stem}.json and .md; actual cost USD {actual:.4f}; spend recorded in SPEND.md")
    return 2 if reason else 0


def _write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def reconcile_text(entry_id: Any, manifest_path: Path) -> str:
    return (f"Check the Anthropic console (Batches, around the 'submitted' time in {manifest_path}) for a batch from "
            f"this run. If NONE exists: run `uv run --project backend python -m support_v2.spend --close {entry_id} "
            f"--actual 0`, delete {manifest_path}, then start again. If one exists: do NOT close entry {entry_id}; in "
            f'{manifest_path} set "batch_id" to the id of that batch and "status": "submitted", then run the same '
            "command with --resume (it collects the batch and settles the entry from the real usage). Never start "
            "a second run.")


def _refuse_rerun(manifest_path: Path, ledger: SpendLedger) -> None:
    """A plain run never starts while a manifest exists (any state) or a P2 reservation is still held."""
    if manifest_path.exists():
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
        if m.get("status") == "submitting":
            raise P2Refused("A previous run reached 'submitting' but never recorded a batch id: a batch MAY exist. "
                            + reconcile_text(m.get("ledger_entry"), manifest_path) + " Nothing was called.")
        raise P2Refused(f"{manifest_path} exists: a batch was already submitted. Use --resume (never a second "
                        "submit), or --rerender if it finished. Nothing was called.")
    held = [r for r in ledger.load()["runs"] if r.get("run") == RUN_NAME and float(r.get("reserved_usd") or 0) > 0]
    if held:
        raise P2Refused(f"P2 ledger entry {held[-1]['id']} still holds a reservation (USD "
                        f"{float(held[-1]['reserved_usd']):.4f}): a batch may be in flight. "
                        + reconcile_text(held[-1]["id"], manifest_path) + " Nothing was called.")


def _load_resume(manifest_path: Path, ledger: SpendLedger) -> dict[str, Any]:
    if not manifest_path.exists():
        raise P2Refused(f"--resume needs {manifest_path}, which does not exist: nothing was submitted from here. "
                        "Nothing was called.")
    m: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    if m.get("status") == "submitting":
        raise P2Refused("The batch id was never recorded: a batch MAY exist. " + reconcile_text(
            m.get("ledger_entry"), manifest_path) + " Nothing was called.")
    entry = next((r for r in ledger.load()["runs"] if r.get("id") == m.get("ledger_entry")), None)
    if m.get("settled") or entry is None or float(entry.get("reserved_usd") or 0) <= 0:
        raise P2Refused("This batch was already settled in the ledger (or its entry was closed by hand): --resume "
                        "would count its cost twice. Use --rerender to rebuild the report. Nothing was called.")
    return m


def run_live(
    items: list[Item], *, client: Any, ledger: SpendLedger, max_cost: float, model: str, data_dir: Path = DATA_DIR,
    out_dir: Path = OUT_DIR, mapping_path: Path = MAPPING_FILE, resume: bool = False, fixtures_dir: Path = FIXTURES_DIR,
    poll_timeout_s: float = POLL_TIMEOUT_MIN * 60, sleep: Callable[[float], None] = time.sleep,
) -> int:
    manifest_path = data_dir / "batch.json"
    results_path = data_dir / "results.jsonl"
    if resume:
        manifest = _load_resume(manifest_path, ledger)
        budget = RunBudget(ledger, int(manifest["ledger_entry"]), float(manifest["max_cost_usd"]))
        reserved = float(manifest["reserved_usd"])
        print(f"RESUME batch {manifest['batch_id']} (ledger entry {manifest['ledger_entry']}); nothing is resubmitted.")
    else:
        _refuse_rerun(manifest_path, ledger)
        requests = render_requests(items, model, fixtures_dir)
        est = estimate(requests, items, model, fixtures_dir)
        print_estimate(est, max_cost)
        check_estimate(est, max_cost)
        try:
            budget = ledger.start_run(RUN_NAME, est["batch_usd_high"], max_cost, johns_ok=True,
                                      note=f"Batch, {len(items)} requests, max_tokens {p2_design.BATCH_MAX_TOKENS}")
        except SpendRefused as exc:
            raise P2Refused(str(exc)) from exc  # start_run recorded the refusal; no batch was created
        reserved = round(float(est["reserve_usd"]), 9)
        try:
            budget.reserve(reserved)
        except CapReached as exc:
            budget.finish("stopped_at_cap")
            raise P2Refused(str(exc)) from exc
        manifest = _submit(client, requests, budget, est, reserved, max_cost, model, manifest_path)
    try:
        wait_for_batch(client, manifest["batch_id"], poll_timeout_s, sleep=sleep)
    except BatchTimeout as exc:
        raise P2Refused(f"{exc}. The batch keeps running and its worst case stays reserved in the ledger. Continue "
                        "with the same command plus --resume; do not start a second run.") from exc
    results = collect_results(client, manifest["batch_id"])
    write_results(results_path, results)
    return settle_and_report(items=items, results=results, budget=budget, reserved=reserved, manifest=manifest,
                             model=model, out_dir=out_dir, mapping_path=mapping_path, manifest_path=manifest_path)


def _submit(client: Any, requests: list[dict[str, Any]], budget: RunBudget, est: dict[str, Any], reserved: float,
            max_cost: float, model: str, manifest_path: Path) -> dict[str, Any]:
    """Write a 'submitting' manifest FIRST, create the batch with no SDK retry, then record the id. Whatever goes
    wrong around `create`, a rerun finds the manifest and refuses."""
    manifest: dict[str, Any] = {
        "status": "submitting", "batch_id": None, "ledger_entry": budget.entry_id, "reserved_usd": reserved,
        "max_cost_usd": max_cost, "estimate_usd": est["batch_usd_high"], "model": model, "n_requests": len(requests),
        "submitted": datetime.now(UTC).isoformat(timespec="seconds")}
    _write_manifest(manifest_path, manifest)
    try:
        batch = client.with_options(max_retries=0, timeout=CREATE_TIMEOUT_S).messages.batches.create(requests=requests)
    except _REFUSED_NOTHING_CREATED as exc:  # the API rejected it: no batch exists, so release the hold
        budget.settle(Reservation(reserved), 0.0)
        budget.finish("failed")
        manifest_path.unlink(missing_ok=True)
        raise P2Refused(f"the API rejected the batch ({type(exc).__name__}); nothing was billed.") from exc
    except BaseException as exc:  # unknown outcome (timeout, 5xx): a batch may exist; keep the worst case held
        budget.finish("failed")
        raise P2Refused(f"batch create failed ({type(exc).__name__}); a batch MAY exist; it was not retried. "
                        + reconcile_text(budget.entry_id, manifest_path)) from exc
    manifest.update(status="submitted", batch_id=batch.id)
    _write_manifest(manifest_path, manifest)
    print(f"submitted batch {batch.id} ({len(requests)} requests); ledger entry {budget.entry_id}")
    return manifest


def print_estimate(est: dict[str, Any], max_cost: float) -> None:
    print(f"P2 estimate: {est['n']} requests {est['sets']}, input {est['input_tokens']} tokens (x"
          f"{est['input_correction']}); Batch USD {est['batch_usd']:.4f} (mean output), "
          f"USD {est['batch_usd_high']:.4f} (p95 output); worst case at max_tokens {est['batch_max_tokens']}: "
          f"reserved USD {est['reserve_usd']:.4f} (per-request UTF-8 bytes bound); --max-cost USD {max_cost:.2f}")


def _finished(manifest: dict[str, Any], out_dir: Path) -> Any:
    """When the batch was settled: the manifest's own record, else the committed report's (a run settled before the
    manifest stored it), else the submit time as a last resort."""
    if manifest.get("finished"):
        return manifest["finished"]
    report_file = out_dir / "p2_router.json"
    if report_file.exists():
        previous = json.loads(report_file.read_text(encoding="utf-8")).get("finished")
        if previous:
            return previous
    return manifest.get("submitted")


def rerender(items: list[Item], *, data_dir: Path, out_dir: Path, mapping_path: Path = MAPPING_FILE) -> int:
    """Re-score the stored raw answers: no API call, no ledger change."""
    manifest_file = data_dir / "batch.json"
    if not manifest_file.exists() or not (data_dir / "results.jsonl").exists():
        raise P2Refused("nothing stored to re-render (no batch.json / results.jsonl). Nothing was called.")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    results = read_results(data_dir / "results.jsonl")
    model = str(manifest["model"])
    run = {"model": model, "max_tokens": p2_design.BATCH_MAX_TOKENS, "batch_id": manifest["batch_id"],
           "ledger_entry": manifest["ledger_entry"], "estimate_usd": manifest["estimate_usd"],
           "reserved_usd": manifest["reserved_usd"], "actual_usd": round(actual_cost_usd(results, model), 6),
           "max_cost_usd": manifest["max_cost_usd"], "mapping_sha256": _mapping_sha(mapping_path),
           "finished": _finished(manifest, out_dir)}
    report = build_report(items, results, run)
    reason = None if report["complete"] and not report["requests"]["missing"] else "not every request succeeded"
    stem = write_report(report, out_dir, reason)
    print(f"re-rendered docs/v2/eval/{stem}.json and .md from the stored answers (no API call)")
    return 2 if reason else 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="P2 live: v1 classify prompt via the Message Batches API")
    add_max_cost_argument(parser, required=False)
    parser.add_argument("--i-have-johns-ok", dest="johns_ok", action="store_true",
                        help="John's typed OK: required for every paid run")
    parser.add_argument("--estimate-only", action="store_true", help="print the estimate and stop (free, no key)")
    parser.add_argument("--resume", action="store_true", help="poll the batch recorded in data/p2_live/batch.json")
    parser.add_argument("--rerender", action="store_true", help="re-score stored answers (no API call)")
    parser.add_argument("--poll-timeout-min", type=float, default=POLL_TIMEOUT_MIN)
    args = parser.parse_args(argv)
    if args.max_cost is None and not (args.estimate_only or args.rerender):
        parser.error("a live run needs an explicit --max-cost USD (the hard cap; the plan's is "
                     f"{DEFAULT_MAX_COST})")
    max_cost = DEFAULT_MAX_COST if args.max_cost is None else float(args.max_cost)
    mapping = load_mapping()
    require_fixed(mapping)
    root = paths.data_root()
    if not paths.available(root):
        raise P2Refused(f"datasets folder {root} is missing (G: only). Nothing was called.")
    items = build_items(root, mapping)
    if args.rerender:
        return rerender(items, data_dir=DATA_DIR, out_dir=OUT_DIR)
    model = priced_model()
    if args.estimate_only:
        reqs = render_requests(items, model)
        est = estimate(reqs, items, model)
        print_estimate(est, max_cost)
        return 0
    if not args.johns_ok:
        raise P2Refused("Every paid run needs John's OK, typed in this session: then pass --i-have-johns-ok. "
                        "Nothing was called.")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise P2Refused("needs ANTHROPIC_API_KEY in the environment; nothing was called.")
    # reads the key from the environment; retries are for the GETs (poll, results). `create` is made with
    # max_retries=0 in `_submit`: the API has no idempotency key, so a retried POST could bill a second batch.
    client = anthropic.Anthropic(timeout=60.0, max_retries=3)
    print(f"LIVE P2 run, model {model}, --max-cost USD {max_cost:g}")
    return run_live(items, client=client, ledger=default_ledger(), max_cost=max_cost, model=model,
                    resume=args.resume, poll_timeout_s=args.poll_timeout_min * 60)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
