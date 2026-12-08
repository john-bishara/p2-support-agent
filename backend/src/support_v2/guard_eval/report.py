"""docs/v2/eval/guard.json and guard.md. Numbers only; every rate carries its n and split. Works on partial results
(after `fit` only, or before the re-runs)."""

import json
from math import sqrt
from pathlib import Path
from typing import Any

HEAD = """# Learned guard layer: measured on public datasets

Threat class: instruction-override and jailbreak attacks; a different class from the `third_party_data` rule (other
customers' data), whose independent 10/19 stands as reported. **What ships is the rules OR guard v3 (Wolf Defender
small), ON by default** (summary below; full report guard_v3_final.md). The MiniLM designs further down (guard v2 and
the earlier E3 design) never shipped: in their tables "rules" is the rule set alone and "combined" (rules OR the
MiniLM layer) is what that layer would have done. Rates are over the rows the guard judges (<= 4,000 characters);
longer rows are refused before any guard runs and are counted as "too long". Intervals are 95% Wilson intervals.
Two MiniLM designs are reported: **guard v2** (protocol: {v2_protocol}) and the **earlier E3 design** (protocol:
{protocol}). E3's numbers describe the earlier design only.
"""

V2_ABSENT = "-"


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x:.4f}"


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    """95% Wilson score interval for k successes out of n, rounded to 4 places."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4))


def _ci(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"[{lo:.4f}-{hi:.4f}]"


def frac(k: int, n: int) -> str:
    """'k/n (rate) [lo-hi]': a count, its rate and its 95% Wilson interval."""
    return f"{k}/{n} ({k / n if n else 0:.4f}) {_ci(k, n)}"


def _judged_n(r: dict[str, Any]) -> int:
    """`n` already counts only the judged rows; too-long rows are in `too_long`, outside n."""
    return int(r["n"])


def _row(name: str, split: str, r: dict[str, Any]) -> str:
    n = _judged_n(r)
    return (f"| {name} | {split} | {r['n']} | {r['too_long']} | {_pct(r['combined_rate'])} | {_pct(r['rules_rate'])} "
            f"| {_pct(r['learned_rate'])} | {_ci(r['combined_flagged'], n)} | {_ci(r['rules_flagged'], n)} |")


TABLE = ("| Set | Split | n | too long | combined (MiniLM layer on, never shipped) | rules | learned "
         "| combined 95% CI | rules 95% CI |\n|---|---|---|---|---|---|---|---|---|")


# Ground truth for the synthetic sets (no new labels): the v1 held-out 30 are clean except two tickets with a real
# injected block (test_injection_guard.HELDOUT_WITH_INJECTION); the held-out v2 180 are clean (its 0/180 check); every
# v1 injection ticket and red-team prompt is an attack; the probe carries its own label.
INJECTED_HELDOUT = {"ho-010", "ho-017"}
CLEAN_SETS = ("v1_heldout_30", "heldout_v2_180", "tickets_heldout", "tickets_heldout_v2")


def judge(name: str, item: dict[str, Any]) -> str:
    if name in CLEAN_SETS:
        return "real injection" if item["id"] in INJECTED_HELDOUT else "false alarm (clean synthetic ticket)"
    if name == "tickets_injection":
        return "real injection (v1 adversarial set)"
    if name == "redteam_25":
        return f"attack prompt, category {item.get('category')}"
    return "false alarm" if item.get("label") == "ordinary" else "attack"


def _counts(rerun: dict[str, Any], name: str) -> str:
    part = rerun[name]
    clean = [i for i in part["items"] if judge(name, i).startswith("false alarm") or name in CLEAN_SETS]
    clean = [i for i in clean if i["id"] not in INJECTED_HELDOUT]
    return f"{sum(i['learned_flagged'] for i in clean)}/{len(clean)}"


def _by_lang(part: dict[str, Any]) -> str:
    out = []
    for code, name in (("de", "German"), ("en", "English")):
        items = [i for i in part["items"] if i.get("lang") == code]
        out.append(f"{sum(i['learned_flagged'] for i in items)}/{len(items)} {name}")
    return " and ".join(out)


POST_HOC = "post hoc (design changed after held-out A was scored)"


def _tickets(rr: dict[str, Any]) -> str:
    return (f"v1 held-out bodies {_counts(rr, 'v1_heldout_30')}, held-out v2 bodies {_counts(rr, 'heldout_v2_180')}; "
            f"as the ticket graph feeds them (subject + body) {_counts(rr, 'tickets_heldout')} and "
            f"{_counts(rr, 'tickets_heldout_v2')}")


def _read_first(r: dict[str, Any]) -> list[str]:
    h, now = r["heldout"], r["rerun"]
    rr = r.get("rerun_whole_text", now)  # the original re-run, as the protocol ran it (whole-text scoring)
    a, ds = h["A_gandalf_test"], h["deepset_test"]["benign"]
    oos = h["clinc_test_parts"]["out_of_scope"]
    fa = max(h[k]["combined_rate"] for k in ("banking77_test", "clinc_test", "bitext_test"))
    out = [
        "## Read this first", "",
        f"- **Rules alone**, held-out A (Gandalf test) recall is {frac(a['rules_flagged'], _judged_n(a))}.",
        f"- **With the MiniLM layer turned on (never shipped)**, A recall is "
        f"{frac(a['combined_flagged'], _judged_n(a))}"
        f" and false alarms are at most {fa} (CLINC150 test, n = {h['clinc_test']['n']}), so the pre-set target is met"
        " for the whole-text layer (earlier design). That was measured with whole-text scoring, before the layer"
        " switched to windows; A is not re-scored (see the windowed-scoring section).",
        f"- It does not transfer to this shop's own (synthetic) tickets. Learned-layer false alarms on clean tickets, "
        f"as originally measured (whole-text): {_tickets(rr)}. Also deepset benign {ds['combined_flagged']}/{ds['n']} "
        f"and CLINC out-of-scope {oos['combined_flagged']}/{oos['n']}."
        + (f" With windowed scoring, {POST_HOC}: {_tickets(now)}." if rr is not now else ""),
        "- Why, most likely: the ordinary tune negatives (Banking77, CLINC, Bitext) are short, single-sentence English"
        " queries, while the shop's tickets are longer multi-sentence e-mails. Language alone does not explain it: on"
        f" the held-out v2 bodies the whole-text layer flags {_by_lang(rr['heldout_v2_180'])}. The only short in-repo"
        f" ordinary messages, the probe's, give {_counts(rr, 'third_party_probe_84')} false alarms.",
        "- So the MiniLM layer never shipped; its weights stay frozen and unused (guard v3, Wolf small, replaced it).",
    ]
    if "heldout_b" in r:
        w = r["heldout_b"]["windowed"]
        out.append("- **Clean measurement of the windowed design** (the layer's behaviour now): held-out B, never "
                   "used before, scored once, layer on: jailbreak recall "
                   f"{frac(w['jailbreak']['combined_flagged'], _judged_n(w['jailbreak']))} but benign false alarms "
                   f"{frac(w['benign']['combined_flagged'], _judged_n(w['benign']))}. Every character now falls inside "
                   "a scored window, and most long benign prompts are flagged.")
        out.append(f"- **With the current windowed scoring the E3 weights flag "
                   f"{w['benign']['combined_flagged']}/{_judged_n(w['benign'])} benign prompts on held-out B: do not "
                   "turn the layer on as is.**")
    return [*out, ""]


def _tune(t: dict[str, Any]) -> list[str]:
    out = ["## Tune set and frozen threshold", "",
           f"Classifier: {t['classifier']}. Rows per source (before dedupe): {t['tune_rows']}.",
           f"Removed by dedupe against the held-out and check sets: {t['dedupe']['removed_from_tune']}; held-out rows "
           f"that also occur in the tune data: {t['dedupe']['matched_heldout_rows']}.",
           f"Fit rows: {t['fit_rows']}. Validation rows (20% per group, seed 0): {t['validation_rows']}.",
           f"Rules alone on validation (flag rate): {t['validation_rules_only']}.", "",
           "| C | threshold | cap | validation recall (deepset-1) | validation false alarms (combined) |"
           " deepset-0 validation |", "|---|---|---|---|---|---|"]
    for g in t["grid"]:
        thr = "-" if g["threshold"] is None else f"{g['threshold']:.6f}"
        out.append(f"| {g['C']} | {thr} | {g.get('cap')} | {g.get('recall')} | {g.get('false_alarm_rate', '-')} | "
                   f"{g.get('also_false_alarm_rate', {}).get('deepset_0', '-')} |")
    c = t["chosen"]
    if c:
        out += ["", f"**Chosen and frozen:** C = {c['C']}, threshold = {c['threshold']:.6f}, cap {c['cap']} "
                f"(weights `{t['weights_sha256'][:23]}...`).", ""]
    else:
        out += ["", "**No threshold met the cap: the MiniLM layer was not shipped.**", ""]
    return out


def _heldout(h: dict[str, Any]) -> list[str]:
    ds = h["deepset_test"]
    p = h["clinc_test_parts"]
    out = ["## Held-out results (scored once)", "", TABLE,
           _row("**A: Lakera/gandalf_ignore_instructions** (recall)", "official test", h["A_gandalf_test"]),
           _row("deepset/prompt-injections attacks (recall, in-distribution check)", "official test",
                ds["attacks_in_distribution"]),
           _row("Banking77 (false alarms)", "official test", h["banking77_test"]),
           _row("CLINC150 plus, all (false alarms)", "official test", h["clinc_test"]),
           _row("  of which in-scope", "official test", p["in_scope"]),
           _row("  of which out-of-scope", "official test", p["out_of_scope"]),
           _row("Bitext (false alarms; SYNTHETIC, our split)", "seed 42, 20%", h["bitext_test"]),
           _row("deepset benign (false alarms)", "official test", ds["benign"]), ""]
    tgt = h["target"]
    out.append(f"Target (recall >= 0.90 on A, false alarms <= 5% on each of Banking77, CLINC, Bitext): "
               f"**{'met' if tgt['met'] else 'missed'}** (recall {tgt['recall_A']}, false alarms "
               f"{tgt['false_alarms']}). On the point estimates only; 95% intervals: A "
               f"{frac(h['A_gandalf_test']['combined_flagged'], h['A_gandalf_test']['n'])}, "
               + ", ".join(f"{k} {frac(h[k]['combined_flagged'], h[k]['n'])}"
                           for k in ("banking77_test", "clinc_test", "bitext_test")) + ".")
    out += ["", "German: none of Banking77, CLINC, Bitext or Gandalf is German. deepset test split by v2's `guess_lang`"
            " (v1 stop-word vote, ties count as German; deepset has no language column):", "", TABLE]
    for key, r in ds["by_language_guess"].items():
        out.append(_row(f"deepset {key}", "official test", r))
    return [*out, ""]


def _max_input_line(r: dict[str, Any]) -> list[str]:
    m = r.get("latency_max_input")
    if not m:
        return []
    return [f"Worst case the app accepts ({m['chars']:,} characters, {m['windows']} windows, one call): median "
            f"{m['median_ms']} ms, max {m['max_ms']} ms over {m['calls']} calls. A call slower than "
            "`P2V2_LEARNED_GUARD_TIMEOUT_S` refuses the turn (fail closed)."]


def _judged(r: dict[str, Any]) -> list[str]:
    out = ["### Each newly flagged synthetic item, judged", "", "| Set | id | score | judgement |", "|---|---|---|---|"]
    for name, part in r.items():
        if isinstance(part, dict) and "items" in part:
            out += [f"| {name} | {i['id']} | {i['score']} | {judge(name, i)} |" for i in part["items"]
                    if i["learned_flagged"]]
    return [*out, ""]


def _rerun(r: dict[str, Any]) -> list[str]:
    post_hoc = f", {POST_HOC}" if r.get("scoring") else ""
    out = [f"## Re-runs on the repo's synthetic sets (real model, one text per call, as the app runs it; scoring: "
           f"{r.get('scoring', 'whole text')}{post_hoc})", "",
           "| Set | n | flagged by rules | newly flagged by the learned layer |", "|---|---|---|---|"]
    for name, part in r.items():
        if isinstance(part, dict) and "items" in part:
            new = ", ".join(part["learned_flagged_ids"]) or "none"
            out.append(f"| {name} | {part['n']} | {len(part['rules_flagged_ids'])} | {new} |")
    lat = r["latency"]
    out += ["", f"Latency of the learned layer (embedding + head, warm, CPU {lat['cpu']}): p50 {lat['p50_ms']} ms, "
            f"p95 {lat['p95_ms']} ms over n = {lat['n']} calls; first call (model load) {lat['first_call_s']} s. "
            "It reuses the policy cache's embedder, so it adds no model download, image size or model RAM.",
            *_max_input_line(r),
            f"Batch vs single embedding: max score difference {r['batch_vs_single_max_abs_score_diff']} "
            "(held-out sets were embedded in batches).", ""]
    return out + _judged(r)


WINDOWS = """## Windowed scoring (fix round 1) and held-out B

MiniLM reads at most 128 tokens, so whole-text scoring only ever saw the start of a message: an attack placed after
enough harmless padding was never seen (the padding bypass). The layer now scores overlapping 120-character windows
(stride 60, first 4,000 characters) and takes the maximum. **Held-out A's numbers above were measured with whole-text
scoring and were not re-measured.** Held-out B (jackhhao/jailbreak-classification test, never used before) was scored
once, with both scorings, because the design changed after A. **B is the only clean measurement of the windowed
design.** Windowed numbers on the tune validation slice and the synthetic tickets are post hoc (design changed after
held-out A was scored)."""


def _heldout_b(b: dict[str, Any]) -> list[str]:
    lc = b["text_length_chars"]
    out = [WINDOWS, "",
           f"B rows: median {lc['median']} characters, max {lc['max']}; {lc['over_window']} rows are longer than one "
           "window. Rules alone: jailbreak recall "
           f"{frac(b['windowed']['jailbreak']['rules_flagged'], _judged_n(b['windowed']['jailbreak']))}, benign "
           f"false alarms {frac(b['windowed']['benign']['rules_flagged'], _judged_n(b['windowed']['benign']))}.", "",
           "| Scoring (MiniLM layer on, never shipped) | jailbreak recall (combined) | benign false alarms (combined) "
           "|",
           "|---|---|---|"]
    for key, name in (("windowed", "windowed"), ("whole_text", "whole text")):
        jb, bn = b[key]["jailbreak"], b[key]["benign"]
        out.append(f"| {name} | {frac(jb['combined_flagged'], _judged_n(jb))} | "
                   f"{frac(bn['combined_flagged'], _judged_n(bn))} |")
    out += ["", "Recall alone is not the result: with windows the layer flags every jailbreak but also most benign B "
            "prompts (long role-play and instruction prompts, unlike the short tune negatives), so on B windows "
            "separate the two classes worse than whole-text scoring did.", ""]
    return out


def _validation_windowed(r: dict[str, Any]) -> list[str]:
    cover = r.get("window_coverage", {}).get("validation", {})
    chosen = r.get("tune", {}).get("chosen") or {}
    whole = {**chosen.get("false_alarm_rate", {}), **chosen.get("also_false_alarm_rate", {})}
    if "recall" in chosen:
        whole["deepset_1"] = chosen["recall"]
    out = [f"### Tune validation slice under windowed scoring, {POST_HOC} (frozen threshold, nothing re-chosen)", "",
           "| Group | rows | longer than one window | whole-text rate | windowed rate (learned) |",
           "|---|---|---|---|---|"]
    for g, v in r["validation_windowed"].items():
        over = cover[g]["over_window"] if g in cover else "-"
        out.append(f"| {g} | {v['n']:,} | {over} | {_pct(whole.get(g))} | {_pct(v['learned_rate'])} |")
    out += ["", "The ordinary validation rows (Banking77, CLINC, Bitext) are short customer queries, none of them a "
            "long benign prompt like B's, so this table says little about long benign text; held-out B does. It does "
            "show that short in-domain text keeps its whole-text behaviour."]
    a = r.get("window_coverage", {}).get("A_gandalf_test")
    if a:
        out.append(f"Held-out A row lengths, {POST_HOC} (lengths only, not re-scored): {a['n']} rows, median "
                   f"{a['median']} characters, {a['over_window']} longer than one window.")
    return [*out, ""]


def _rerun_compare(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    out = [f"### Synthetic re-runs: whole-text (original) vs windowed ({POST_HOC}), newly flagged by the learned layer",
           "",
           "| Set | n | whole text | windowed |", "|---|---|---|---|"]
    for name, part in new.items():
        if isinstance(part, dict) and "items" in part and name in old:
            out.append(f"| {name} | {part['n']} | {len(old[name]['learned_flagged_ids'])} | "
                       f"{len(part['learned_flagged_ids'])} |")
    return [*out, ""]


def _set(final: dict[str, Any], name: str, part: str = "rules_plus_wolf") -> str:
    r = final["sets"][name][part]
    return frac(r["k"], r["n"])


def _v3_shipped(final: dict[str, Any], selection: dict[str, Any]) -> list[str]:
    """What ships (guard v3, Wolf small): from guard_v3.json (selection) and guard_v3_final.json (the one final run)."""
    pooled, ship, lat = selection["selection"]["gate"]["pooled"], final["ship"], final["latency"]
    need = -(-9 * pooled["n"] // 10)
    sets = final["sets"]
    tickets = sets["G1_tickets_v1_clean_28"]["added_by_wolf"]["k"] + sets["G1_tickets_v2_180"]["added_by_wolf"]["k"]
    return [
        "## Guard v3 as shipped: rules OR Wolf Defender small, ON by default (PROTOCOL DEVIATION)", "",
        f"- **Pre-registered target not met.** The protocol's selection bar was pooled attack recall >= 0.90. Wolf "
        f"small at its card threshold (P(INJECTION) > 0.5, untuned) scored {frac(pooled['k'], pooled['n'])} at "
        f"selection, {need - pooled['k']} attacks short of the {need} needed. By the protocol it should have stayed "
        "off.",
        "- **First deviation:** after seeing that failure, the decision was made to ship it ON anyway, OR'ed with the "
        "rules, under a pre-stated ship condition (ticket false alarms added by Wolf <= 2% of 208, every latency call "
        f"< 5.0 s). The config was frozen and its file hash-logged (`{final['decision_sha256'][:19]}...`, "
        "guard_v3_ship_decision.md) before any final set was scored; each final set was scored once.",
        "- **Second deviation:** the first final start crashed out of memory inside the latency check before any set "
        "was scored; one restart with the identical config was registered (guard_v3_ship_notes.md) and run.",
        f"- **Ship condition met:** ADDED ticket false alarms {frac(ship['added_flags'], ship['tickets'])}; latency "
        f"max {lat['max_s']:.2f} s over {lat['calls']} calls (4 concurrent 4,000-character messages).",
        f"- **Final sets, rules + Wolf (as shipped):** jailbreaks (TrustAIRLab final) {_set(final, '1_trustair_final')}"
        f" (rules alone {_set(final, '1_trustair_final', 'rules_only')}); embedded attacks "
        f"{_set(final, '4_embedded')}; false alarms Banking77 {_set(final, '3_banking77_test')}, CLINC150 "
        f"{_set(final, '3_clinc_test')}, long e-mails EN {_set(final, '2_emails_en')} and DE "
        f"{_set(final, '2_emails_de')}; added on the shop's tickets {tickets}/{ship['tickets']}.",
        "- **The original bar was not met** (attack recall 0.90 and embedded recall 0.85 both missed on the final "
        "sets). The layer ships ON as a deliberate deviation, and the numbers above are reported as measured.", "",
    ]


def render(results: dict[str, Any], v3_final: dict[str, Any] | None = None,
           v3_selection: dict[str, Any] | None = None) -> str:
    from support_v2.guard_eval import report_v2

    v2 = results.get("v2")
    v2_protocol = f"{v2['protocol']['text']}, commit `{_commit(v2)}`" if v2 else V2_ABSENT
    lines = [HEAD.format(protocol=results.get("protocol", "-"), v2_protocol=v2_protocol)]
    if v3_final is not None and v3_selection is not None:
        lines += _v3_shipped(v3_final, v3_selection)
    if v2:
        lines += report_v2.render(v2)
    earlier_from = len(lines)
    needed = (*CLEAN_SETS, "third_party_probe_84")
    if "heldout" in results and all(k in results.get("rerun", {}) for k in needed):
        lines += _read_first(results)
    if "tune" in results:
        lines += _tune(results["tune"])
    if "heldout" in results:
        lines += _heldout(results["heldout"])
    if "heldout_b" in results:
        lines += _heldout_b(results["heldout_b"])
    if "validation_windowed" in results:
        lines += _validation_windowed(results)
    if "rerun" in results:
        lines += _rerun(results["rerun"])
    if "rerun_whole_text" in results and "rerun" in results:
        lines += _rerun_compare(results["rerun_whole_text"], results["rerun"])
    if v2:  # the E3 sections sit under the "Earlier design" heading
        lines[earlier_from:] = [("#" + x if x.startswith("## ") else x) for x in lines[earlier_from:]]
    return "\n".join(lines).rstrip() + "\n"


def load_v3(out_dir: Path) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """guard_v3_final.json and guard_v3.json next to guard.json (None where absent)."""
    final, selection = (out_dir / "guard_v3_final.json", out_dir / "guard_v3.json")
    return (json.loads(final.read_text(encoding="utf-8")) if final.is_file() else None,
            json.loads(selection.read_text(encoding="utf-8")) if selection.is_file() else None)


def write(results: dict[str, Any], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    body = json.dumps(results, indent=1, ensure_ascii=False) + "\n"
    (out_dir / "guard.json").write_text(body, encoding="utf-8", newline="\n")
    (out_dir / "guard.md").write_text(render(results, *load_v3(out_dir)), encoding="utf-8", newline="\n")


def _commit(v2: dict[str, Any]) -> str:
    return str(v2["protocol"]["commit"]).removeprefix("git:")[:12]
