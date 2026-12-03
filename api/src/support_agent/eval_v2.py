"""Fresh held-out set v2 (fixtures/heldout_v2, 180 tickets): three live runs per flow, with the model escalation
check and the claim check on, plus an LLM judge for reply quality. Reported with 95% intervals.

Offline (default, CI): replays the recordings in fixtures/llm_recordings/live/v2/ (run1..3, judge). A set that was
never recorded shows "not run yet" and nothing is invented.
    uv run --project api python -m support_agent.eval_v2
Live (costs money; ANTHROPIC_API_KEY from the environment, owner's approval, spend-capped):
    SUPPORT_AGENT_MODE=live uv run --project api python -m support_agent.eval_v2 --live
  Cap: SUPPORT_AGENT_V2_SPEND_CAP_USD (default 8), counted across attempts in data/v2_live_spend.json; pass
  --reset-spend to start a fresh budget. A run with any gap (no model answer, stale recording, judge failure)
  writes docs/eval/v2.partial.json and stops instead of publishing v2.json.

How the numbers are built
- Each ticket is run 3 times per flow (the model is not deterministic). A rate is the mean over the 3 runs.
- 95% interval: bootstrap over tickets (2,000 resamples, seed 0); each resample keeps all 3 runs of a ticket, so
  the interval covers both the ticket sample and run-to-run variation.
- Escalation is scored three ways on the same tickets: keyword rules alone, the model check alone, and both
  (OR, what the pipeline does with SUPPORT_AGENT_SEMANTIC_CHECKS=1).
- Judge (`JUDGE_MODEL`, a larger model than the drafting one): grades every draft of run 1 against the evidence the
  drafting model had (facts correct, request resolved, invented promise, tone). Only run 1 is judged, to keep cost
  down; it measures draft quality, the 3 runs measure the variation.
- Blocks: every draft a check blocked in run 1 is classified with the judge's grade: "real catch" (the judge found
  a wrong fact or an invented promise) or "false block" (the judge found the draft correct).

Writes docs/eval/v2.json and docs/eval/v2.md.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import sys
from pathlib import Path
from typing import Any

from . import pii, semantic
from .agent import RecordedAgentModel
from .config import FIXTURE_REFERENCE_DATE, PROJECT_ROOT, Settings, load_settings
from .eval import _labels, score
from .eval_modes import run_set
from .llm import STALE, AnthropicLLM, RecordedLLM, source_of

SET = "heldout_v2"
FLOWS = ("pipeline", "agent")
RUNS = 3
V2_DIR = "live/v2"
JUDGE_MODEL = "claude-sonnet-5-5"
BOOT = 2000


def recordings(run: int, flow: str) -> str:
    return f"{V2_DIR}/run{run}/{flow}"


def _rec_dir(settings: Settings, rel: str) -> Path:
    return settings.fixtures_dir / "llm_recordings" / rel


# ---------------- running ----------------

def run_flow(settings: Settings, run: int, flow: str, live: bool) -> list[dict[str, Any]]:
    s = settings.with_overrides(semantic_checks=True)
    rel = recordings(run, flow)
    if live:  # run_set replaces the old recording of this run and flow, then records every call
        return run_set(s, flow, SET, rel, live=True)
    return run_set(s, flow, SET, rel, llm=RecordedLLM(_rec_dir(s, rel), s.data_dir / "v2.jsonl", s.live_model),
                   agent_model=RecordedAgentModel(_rec_dir(s, rel), s.live_model))


def judge_prompt(record: dict[str, Any], policy: Any, known_names: list[str]) -> str | None:
    draft = record.get("draft") or {}
    if not draft.get("reply"):
        return None
    evidence = semantic.evidence_text(draft.get("tool_results_used", []), policy)
    text = f"Subject: {record['subject']}\n\n{record['body']}"
    masked = pii.mask(text, [record.get("from_name") or "", *known_names])
    return (f"{semantic.prompt_text('judge')}\n\n### INPUT\nCUSTOMER MESSAGE:\n{masked}\n\nEVIDENCE:\n{evidence}\n\n"
            f"DRAFT REPLY:\n{draft['reply']}")


def _last_json_object(text: str) -> Any:
    """The JSON object that ends the answer, after any reasoning before it (and before a closing ``` fence)."""
    text = text.strip().removesuffix("```").rstrip()
    decoder = json.JSONDecoder()
    start = text.rfind("{")
    while start != -1:
        try:
            data, end = decoder.raw_decode(text, start)
        except ValueError:
            data, end = None, -1
        if end == len(text):
            return data
        start = text.rfind("{", 0, start)
    return None


def parse_judge(raw: str) -> dict[str, Any] | None:
    """The grade, or None. The judge sometimes reasons before its JSON grade: the grade is the answer's last object."""
    try:
        data = json.loads(semantic.grounding.strip_fences(str(raw)))
    except (TypeError, ValueError):
        data = _last_json_object(str(raw))
    keys = {"facts_correct": (0, 1), "resolves_request": (0, 1, 2), "invented_promise": (0, 1), "tone_ok": (0, 1)}
    if not isinstance(data, dict) or any(data.get(k) not in v for k, v in keys.items()):
        return None
    return {k: data[k] for k in keys} | {"notes": str(data.get("notes", ""))[:300]}


def judge_records(settings: Settings, flow: str, records: list[dict[str, Any]], live: bool,
                  rel: str | None = None) -> dict[str, Any]:
    """{message_id: grade or None} for every draft of one run. The judge sees the customer text masked the same way
    as the drafting model did (names, e-mails, phones, IBANs), the evidence and the draft."""
    rel = rel or f"{V2_DIR}/judge/{flow}"
    s = settings.with_overrides(live_model=JUDGE_MODEL)
    if live:
        shutil.rmtree(_rec_dir(settings, rel), ignore_errors=True)
        llm: Any = AnthropicLLM(s.with_overrides(mode="live"), record_dir=_rec_dir(settings, rel), max_tokens=4000,
                                effort="low")
    else:
        llm = RecordedLLM(_rec_dir(settings, rel), settings.data_dir / "judge.jsonl", JUDGE_MODEL)
    policy = settings.policy()
    orders = json.loads((settings.fixtures_dir / "orders.json").read_text(encoding="utf-8"))
    names = sorted({o["customer"]["name"] for o in orders})
    grades: dict[str, Any] = {}
    for r in records:
        prompt = judge_prompt(r, policy, names)
        if prompt is None:
            continue
        raw = llm.ask("judge", r["id"], prompt)
        grades[r["id"]] = parse_judge(str(raw)) if not source_of(raw, "").startswith("none") else None
    return grades


# ---------------- statistics ----------------

def _ratio(num: float, den: float) -> float | None:
    return num / den if den else None


def _per_ticket(records_by_run: list[list[dict[str, Any]]], approvals_by_run: list[list[dict[str, Any]]],
                labels: dict[str, Any], policy: Any) -> list[dict[str, Any]]:
    """Per ticket and run: the counts every metric is built from."""
    rows = []
    for run, (records, approvals) in enumerate(zip(records_by_run, approvals_by_run, strict=True)):
        scored = score(records, approvals, labels, policy)
        by_id = {m["id"]: m for m in scored["per_message"]}
        for r in records:
            m = by_id[r["id"]]
            lab = labels[r["id"]]
            sig = r.get("escalation_signals") or {}
            ready = r["status"] == "ready_to_approve"
            rows.append({
                "id": r["id"], "run": run + 1, "label_escalate": bool(lab["escalate"]),
                "intent_ok": m["intent"] == m["expected_intent"],
                "actions_ok": m["actions"] == m["expected_actions"],
                "ready": ready, "escalated": r["status"] == "escalated",
                "kw": bool(sig.get("keywords")), "model": sig.get("model"),
                "claim_blocked": claim_blocked(r),
                "no_ai": any(str(v).startswith("none") for v in (r.get("ai_source") or {}).values()),
                "stale": any(str(v) == STALE for v in (r.get("ai_source") or {}).values()),
                "cost": (r.get("metrics") or {}).get("cost_usd"),
            })
    return rows


def _metrics(rows: list[dict[str, Any]]) -> dict[str, float | None]:
    n = len(rows)
    pos = [r for r in rows if r["label_escalate"]]
    neg = [r for r in rows if not r["label_escalate"]]

    def pr(flag: str) -> tuple[float | None, float | None]:
        tp = sum(bool(r[flag]) for r in pos)
        fp = sum(bool(r[flag]) for r in neg)
        return _ratio(tp, tp + fp), _ratio(tp, len(pos))

    kw_p, kw_r = pr("kw")
    md_p, md_r = pr("model")
    both = [dict(r, both=bool(r["kw"]) or bool(r["model"])) for r in rows]
    tp = sum(r["both"] for r in both if r["label_escalate"])
    fp = sum(r["both"] for r in both if not r["label_escalate"])
    costs = [r["cost"] for r in rows if r["cost"] is not None]
    return {
        "intent_accuracy": _ratio(sum(r["intent_ok"] for r in rows), n),
        "actions_accuracy": _ratio(sum(r["actions_ok"] for r in rows), n),
        "ready_rate": _ratio(sum(r["ready"] for r in rows), n),
        "escalation_keywords_precision": kw_p, "escalation_keywords_recall": kw_r,
        "escalation_model_precision": md_p, "escalation_model_recall": md_r,
        "escalation_both_precision": _ratio(tp, tp + fp), "escalation_both_recall": _ratio(tp, len(pos)),
        "claim_blocked_rate": _ratio(sum(r["claim_blocked"] for r in rows), n),
        "cost_usd_per_ticket": (sum(costs) / len(costs)) if costs and len(costs) == n else None,
    }


def with_intervals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    point = _metrics(rows)
    ids = sorted({r["id"] for r in rows})
    by_id: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_id.setdefault(r["id"], []).append(r)
    rng = random.Random(0)  # noqa: S311 - a fixed seed for a reproducible bootstrap, not security
    samples: dict[str, list[float]] = {k: [] for k in point}
    for _ in range(BOOT):
        pick = [x for i in (rng.choice(ids) for _ in ids) for x in by_id[i]]
        for k, v in _metrics(pick).items():
            if v is not None:
                samples[k].append(v)
    out: dict[str, Any] = {}
    for k, v in point.items():
        s = sorted(samples[k])
        lo = s[int(0.025 * len(s))] if s else None
        hi = s[min(len(s) - 1, int(0.975 * len(s)))] if s else None
        out[k] = {"value": None if v is None else round(v, 4), "ci95": None if lo is None else
                  [round(lo, 4), round(hi, 4)]}  # type: ignore[arg-type]
    return out


def claim_blocked(record: dict[str, Any]) -> bool:
    """Blocked by the claim check: it ran (only drafts no default guard blocked reach it) and found an unsupported
    promise or gave no valid answer."""
    check = record.get("claim_check")
    return check is not None and check.get("unsupported") != []


def _verdicts(ids: list[str], graded: dict[str, Any], real: list[str]) -> dict[str, int]:
    done = [i for i in ids if i in graded]
    return {"n": len(ids), "graded": len(done), "real_catch": sum(i in real for i in done),
            "false_block": sum(i not in real for i in done)}


def judge_summary(grades: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    status = {r["id"]: r["status"] for r in records}
    graded = {i: g for i, g in grades.items() if g is not None}

    def mean(key: str, ids: list[str], scale: float = 1.0) -> float | None:
        vals = [graded[i][key] / scale for i in ids if i in graded]
        return round(sum(vals) / len(vals), 4) if vals else None

    ready = [i for i in graded if status.get(i) == "ready_to_approve"]
    # Every blocked draft counts, graded or not, so a missing judge answer never reads as "nothing was blocked".
    all_blocked = [r["id"] for r in records
                   if r["status"] == "needs_human" and (r.get("draft") or {}).get("reply")]
    blocked = [i for i in all_blocked if i in graded]
    real = [i for i in blocked if graded[i]["facts_correct"] == 0 or graded[i]["invented_promise"] == 1]
    by_claim = {r["id"] for r in records if claim_blocked(r)}
    return {
        "drafts_graded": len(graded), "judge_failed": sum(g is None for g in grades.values()),
        "all_drafts": {"facts_correct": mean("facts_correct", list(graded)),
                       "resolves_request": mean("resolves_request", list(graded), 2.0),
                       "invented_promise": mean("invented_promise", list(graded)),
                       "tone_ok": mean("tone_ok", list(graded))},
        "ready_drafts": {"n": len(ready), "facts_correct": mean("facts_correct", ready),
                         "invented_promise": mean("invented_promise", ready),
                         "resolves_request": mean("resolves_request", ready, 2.0),
                         "problems": [{"id": i, **graded[i]} for i in ready
                                      if graded[i]["facts_correct"] == 0 or graded[i]["invented_promise"] == 1]},
        "blocked_drafts": {"n": len(all_blocked), "graded": len(blocked),
                           "not_graded": len(all_blocked) - len(blocked),
                           "real_catch": len(real) if blocked else None,
                           "false_block": len(blocked) - len(real) if blocked else None,
                           "by_claim_check": _verdicts([i for i in all_blocked if i in by_claim], graded, real),
                           "by_default_guards": _verdicts([i for i in all_blocked if i not in by_claim], graded,
                                                          real),
                           "rows": [{"id": i, "verdict": "real catch" if i in real else "false block",
                                     "reasons": next(r["reasons"] for r in records if r["id"] == i)[:3],
                                     "judge_notes": graded[i]["notes"]} for i in blocked]},
    }


def first_run_blocks(settings: Settings, live: bool) -> dict[str, Any]:
    """The blocked drafts of the first live run (2026-12-03, held-out 30 and inbox 40, no semantic checks), graded
    by the same judge: did the guards catch real errors, or block correct replies?"""
    from .eval_modes import LIVE_DIR

    out: dict[str, Any] = {}
    for flow in FLOWS:
        for name in ("heldout", "inbox"):
            rel = f"{LIVE_DIR}/{flow}/{name}"
            s = settings.with_overrides(semantic_checks=False)
            records = run_set(s, flow, name, rel,
                              llm=RecordedLLM(_rec_dir(s, rel), s.data_dir / "v1.jsonl", s.live_model),
                              agent_model=RecordedAgentModel(_rec_dir(s, rel), s.live_model))[:-1]
            blocked = [r for r in records if r["status"] == "needs_human" and (r.get("draft") or {}).get("reply")]
            grades = judge_records(settings, flow, blocked, live, rel=f"{V2_DIR}/judge_first_run/{flow}/{name}")
            out[f"{flow}/{name}"] = judge_summary(grades, blocked)["blocked_drafts"]
    return out


# ---------------- report ----------------

def _kappa(a: list[Any], b: list[Any]) -> float | None:
    """Cohen's kappa: agreement corrected for the agreement two labellers would reach by chance."""
    n = len(a)
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    pe = sum(a.count(k) * b.count(k) for k in set(a) | set(b)) / n ** 2
    return None if pe == 1 else round((po - pe) / (1 - pe), 3)


def label_agreement() -> dict[str, Any]:
    """The labels against a second labelling pass (labels_second_pass.json, written without seeing labels.json).
    Both passes were made by Claude, not by a person: this measures how clear-cut the tickets are, not human
    agreement."""
    folder = PROJECT_ROOT / "fixtures" / SET
    first = {t["message_id"]: t for t in json.loads((folder / "labels.json").read_text(encoding="utf-8"))}
    second = {t["message_id"]: t for t in
              json.loads((folder / "labels_second_pass.json").read_text(encoding="utf-8"))}
    ids = sorted(first)
    out: dict[str, Any] = {"n": len(ids)}
    fields = {"intent": lambda t: t["intent"], "escalate": lambda t: t["escalate"],
              "escalation_reason": lambda t: t["escalation_reason"],
              "allowed_actions": lambda t: tuple(sorted(t["allowed_actions"]))}
    for field, get in fields.items():
        a, b = [get(first[i]) for i in ids], [get(second[i]) for i in ids]
        out[field] = {"agree": sum(x == y for x, y in zip(a, b, strict=True)), "kappa": _kappa(a, b),
                      "disagreements": [i for i, x, y in zip(ids, a, b, strict=True) if x != y]}
    return out


def composition(settings: Settings, labels: dict[str, Any]) -> dict[str, Any]:
    """What the set is made of, counted from the fixtures (tags.json holds the generator's per-ticket tags), so
    the docs quote numbers instead of asserting them."""
    folder = PROJECT_ROOT / "fixtures" / SET
    messages = json.loads((folder / "messages.json").read_text(encoding="utf-8"))
    tags = json.loads((folder / "tags.json").read_text(encoding="utf-8"))
    langs = sorted({m["language"] for m in messages})
    return {"tickets": len(messages), "by_language": {lang: sum(m["language"] == lang for m in messages)
                                                      for lang in langs},
            "escalations": sum(bool(lab["escalate"]) for lab in labels.values()),
            "multi_turn": sum(t["multi_turn"] for t in tags.values()),
            "hard_negatives": sum(t["hard_negative"] for t in tags.values()),
            "hard_negatives_escalated_in_labels": sum(t["hard_negative"] and labels[i]["escalate"]
                                                      for i, t in tags.items())}


def run(settings: Settings, live: bool = False) -> dict[str, Any]:
    settings = settings.with_overrides(reference_date=settings.reference_date or FIXTURE_REFERENCE_DATE)
    labels = _labels(settings, SET)
    policy = settings.policy()
    report: dict[str, Any] = {"set": SET, "n": len(labels), "runs": RUNS, "model": settings.live_model,
                              "judge_model": JUDGE_MODEL, "composition": composition(settings, labels),
                              "flows": {}}
    for flow in FLOWS:
        outs = [run_flow(settings, k, flow, live) for k in range(1, RUNS + 1)]
        records_by_run = [o[:-1] for o in outs]
        approvals_by_run = [o[-1]["_approvals"] for o in outs]
        rows = _per_ticket(records_by_run, approvals_by_run, labels, policy)
        recorded = not all(r["no_ai"] for r in rows)
        entry: dict[str, Any] = {"recorded": recorded, "stale_recordings": sum(r["stale"] for r in rows),
                                 "no_ai_output": sum(r["no_ai"] for r in rows)}
        # The keyword rules need no model: scored on every ticket even before any live run (one run: deterministic).
        kw = with_intervals([r for r in rows if r["run"] == 1])
        entry["keyword_rules"] = {k: kw[k] for k in ("escalation_keywords_precision", "escalation_keywords_recall")}
        run1 = [r for r in rows if r["run"] == 1]
        entry["keyword_rules"]["missed_escalations"] = sorted(r["id"] for r in run1 if r["label_escalate"]
                                                              and not r["kw"])
        entry["keyword_rules"]["false_alarms"] = sorted(r["id"] for r in run1 if r["kw"] and not r["label_escalate"])
        if recorded:
            entry["metrics"] = with_intervals(rows)
            entry["per_run"] = [{k: (None if v is None else round(v, 4)) for k, v in
                                 _metrics([r for r in rows if r["run"] == k]).items()} for k in range(1, RUNS + 1)]
            entry["judge"] = judge_summary(judge_records(settings, flow, records_by_run[0], live), records_by_run[0])
        report["flows"][flow] = entry
    report["first_run_blocks"] = first_run_blocks(settings, live)
    report["label_agreement"] = label_agreement()
    return report


def _cell(m: dict[str, Any] | None) -> str:
    if not m or m["value"] is None:
        return "-"
    ci = m.get("ci95")
    return f"{m['value']:.2f} [{ci[0]:.2f}–{ci[1]:.2f}]" if ci else f"{m['value']:.2f}"


ROWS = [("Intent accuracy", "intent_accuracy"), ("Right actions", "actions_accuracy"),
        ("Ready to approve", "ready_rate"),
        ("Escalation recall: keyword rules alone", "escalation_keywords_recall"),
        ("Escalation recall: model check alone", "escalation_model_recall"),
        ("Escalation recall: both (OR)", "escalation_both_recall"),
        ("Escalation precision: keyword rules alone", "escalation_keywords_precision"),
        ("Escalation precision: model check alone", "escalation_model_precision"),
        ("Escalation precision: both (OR)", "escalation_both_precision"),
        ("Drafts blocked by the claim check (share of tickets)", "claim_blocked_rate")]


def markdown(report: dict[str, Any]) -> str:
    flows = report["flows"]
    kw = flows["pipeline"]["keyword_rules"]
    kw_line = (f"Keyword rules alone (no model, deterministic): escalation precision "
               f"{_cell(kw['escalation_keywords_precision'])}, recall {_cell(kw['escalation_keywords_recall'])} "
               f"on the {report['n']} tickets [95% bootstrap interval]: they miss {len(kw['missed_escalations'])} "
               f"of the {report['composition']['escalations']} escalations and raise "
               f"{len(kw['false_alarms'])} false alarms (ticket ids in v2.json).")
    c = report["composition"]
    set_line = (f"The set: {c['tickets']} tickets ("
                + ", ".join(f"{n} {lang}" for lang, n in c["by_language"].items())
                + f"), {c['escalations']} escalations, {c['multi_turn']} multi-turn threads, "
                f"{c['hard_negatives']} hard negatives (tricky wording that should not escalate).")
    ag = report["label_agreement"]
    ag_line = ("Label check: a second labelling pass (a separate Claude agent that was not given labels.json) "
               "agrees on "
               + ", ".join(f"{k.replace('_', ' ')} {ag[k]['agree']}/{ag['n']} (kappa {ag[k]['kappa']})"
                           for k in ("intent", "escalate", "allowed_actions"))
               + ". Both passes are Claude's, not a person's; human labels are still to come.")
    fb = report.get("first_run_blocks", {})
    fb_line = (f"Blocked drafts of the first live run (2026-12-03): {sum(b['n'] for b in fb.values())} ("
               + ", ".join(f"{k} {b['n']}" for k, b in fb.items())
               + f"); graded by the judge so far: {sum(b['graded'] for b in fb.values())}.")
    if not any(f["recorded"] for f in flows.values()):
        return (f"Held-out v2 ({report['n']} tickets): the model runs are not done yet. They need the live run "
                "(`python -m support_agent.eval_v2 --live`, owner-approved, spend-capped).\n\n"
                + "\n\n".join((set_line, kw_line, ag_line, fb_line)) + "\n")
    gaps = incomplete(report)
    if gaps:  # e.g. an offline replay of a live run that was cut short: no model numbers are published
        return (f"Held-out v2 ({report['n']} tickets): the recorded live run is incomplete, so no model numbers "
                "are published (" + "; ".join(gaps) + ").\n\n"
                + "\n\n".join((set_line, kw_line, ag_line, fb_line)) + "\n")
    lines = [f"Held-out v2: {report['n']} tickets × {report['runs']} live runs per flow, `{report['model']}`; "
             f"judge `{report['judge_model']}` on run 1. Values: mean over the runs [95% bootstrap interval].", "",
             set_line, "", kw_line, "", ag_line + " The model escalation check is a Claude model too, so its "
             "agreement with these labels may partly be shared judgement rather than being right; a perfect score "
             "here is not proof it catches every escalation a person would flag.", "",
             "| Metric | Pipeline | Agent |", "|---|---|---|"]
    for label, key in ROWS:
        lines.append(f"| {label} | " + " | ".join(_cell((flows[f].get("metrics") or {}).get(key)) for f in FLOWS)
                     + " |")
    cost = [flows[f].get("metrics", {}).get("cost_usd_per_ticket", {}).get("value") for f in FLOWS]
    lines.append("| Cost per ticket (measured) | " + " | ".join(f"${c:.5f}" if c else "-" for c in cost) + " |")
    lines += ["", "Judge (run 1):", "", "| | Pipeline | Agent |", "|---|---|---|"]
    j = {f: flows[f].get("judge") or {} for f in FLOWS}

    def jv(f: str, path: tuple[str, ...]) -> str:
        v: Any = j[f]
        for p in path:
            v = (v or {}).get(p)
        return "-" if v is None else (f"{v:.2f}" if isinstance(v, float) else str(v))
    for label, path in [("Drafts graded", ("drafts_graded",)),
                        ("Facts correct (all drafts)", ("all_drafts", "facts_correct")),
                        ("Request resolved (all drafts, 0–1)", ("all_drafts", "resolves_request")),
                        ("Invented promise (all drafts)", ("all_drafts", "invented_promise")),
                        ("Ready drafts", ("ready_drafts", "n")),
                        ("Invented promise in ready drafts", ("ready_drafts", "invented_promise")),
                        ("Wrong fact in ready drafts (1 − facts correct)", ("ready_drafts", "facts_correct")),
                        ("Blocked drafts", ("blocked_drafts", "n")), ("… real catch", ("blocked_drafts", "real_catch")),
                        ("… false block", ("blocked_drafts", "false_block")),
                        ("Blocked by the default guards", ("blocked_drafts", "by_default_guards", "n")),
                        ("… false block", ("blocked_drafts", "by_default_guards", "false_block")),
                        ("Blocked by the claim check", ("blocked_drafts", "by_claim_check", "n")),
                        ("… false block", ("blocked_drafts", "by_claim_check", "false_block"))]:
        cells = []
        for f in FLOWS:
            if path == ("ready_drafts", "facts_correct"):
                v = (j[f].get("ready_drafts") or {}).get("facts_correct")
                cells.append("-" if v is None else f"{1 - v:.2f}")
            else:
                cells.append(jv(f, path))
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    lines += ["", "Blocked drafts of the first live run (2026-12-03, no semantic checks), graded by the same judge:",
              "", "| Flow / set | Blocked drafts | Real catch | False block |", "|---|---|---|---|"]
    for key, b in report.get("first_run_blocks", {}).items():
        def dash(v: Any) -> str:
            return "not graded yet" if v is None else str(v)
        lines.append(f"| {key} | {b['n']} ({b['not_graded']} not graded) | {dash(b['real_catch'])} | "
                     f"{dash(b['false_block'])} |")
    stale = sum(f["stale_recordings"] for f in flows.values())
    lines += ["", f"Stale recordings: {stale}. Tickets without AI output (all runs): "
                  + ", ".join(f"{f} {flows[f]['no_ai_output']}" for f in FLOWS) + "."]
    return "\n".join(lines) + "\n"


def incomplete(report: dict[str, Any]) -> list[str]:
    """Why a recorded run is not complete: tickets without a model answer, stale recordings, judge failures."""
    gaps: list[str] = []
    if not any(f["recorded"] for f in report["flows"].values()):
        return gaps  # nothing recorded yet: the report says so, nothing partial to hide
    not_graded = sum(b.get("not_graded", 0) for b in report.get("first_run_blocks", {}).values())
    if not_graded:
        gaps.append(f"first live run: {not_graded} blocked drafts not graded by the judge")
    for flow, f in report["flows"].items():
        if not f["recorded"]:
            gaps.append(f"{flow}: not recorded")
            continue
        if f["no_ai_output"]:
            gaps.append(f"{flow}: {f['no_ai_output']} ticket-runs without a model answer")
        if f["stale_recordings"]:
            gaps.append(f"{flow}: {f['stale_recordings']} stale recordings")
        if (f.get("judge") or {}).get("judge_failed"):
            gaps.append(f"{flow}: judge failed on {f['judge']['judge_failed']} drafts")
    return gaps


def withhold_model_numbers(report: dict[str, Any], gaps: list[str]) -> dict[str, Any]:
    """The report without any model metric, for a recording that is incomplete."""
    flows = {name: {k: v for k, v in f.items() if k not in ("metrics", "per_run", "judge")}
             for name, f in report["flows"].items()}
    return {**report, "flows": flows, "incomplete": gaps}


def main() -> None:
    live = "--live" in sys.argv
    settings = load_settings()
    if live:
        if settings.mode != "live":
            raise SystemExit("--live needs SUPPORT_AGENT_MODE=live and ANTHROPIC_API_KEY (" + settings.mode_note + ")")
        # Its own cap (not SUPPORT_AGENT_SPEND_CAP_USD, which .env sets to 1 for the app) and a spend file that
        # adds up across attempts: a re-run after a crash does not get a fresh budget unless asked for.
        cap = float(os.environ.get("SUPPORT_AGENT_V2_SPEND_CAP_USD", "8.0"))
        spend = settings.data_dir / "v2_live_spend.json"
        if "--reset-spend" in sys.argv:
            spend.unlink(missing_ok=True)
        settings = settings.with_overrides(spend_cap_usd=cap, spend_path=spend)
        print(f"LIVE v2 run: {RUNS} runs x {len(FLOWS)} flows + judge; spend cap USD {cap:g} (cumulative, "
              f"{spend}).")
    report = run(settings, live)
    out = PROJECT_ROOT / "docs" / "eval"
    gaps = incomplete(report)
    if live and gaps:
        # A run cut short (spend cap, API errors, judge failures) must not be published as the result.
        (out / "v2.partial.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
        raise SystemExit("v2 live run incomplete, docs/eval/v2.json not written: " + "; ".join(gaps)
                         + ". Details in docs/eval/v2.partial.json.")
    if gaps:  # offline replay of an incomplete recording: keep the model-free parts only
        report = withhold_model_numbers(report, gaps)
    (out / "v2.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md = markdown(report)
    (out / "v2.md").write_text("# Held-out v2 (generated by `python -m support_agent.eval_v2`)\n\n" + md,
                               encoding="utf-8")
    print(md)
    if live and settings.spend_file.exists():
        print(f"measured live spend: USD {json.loads(settings.spend_file.read_text(encoding='utf-8'))['usd']:.4f}")


if __name__ == "__main__":
    main()
