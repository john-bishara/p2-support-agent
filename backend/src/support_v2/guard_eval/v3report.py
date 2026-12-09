"""Render docs/v2/eval/guard_v3.md from guard_v3.json: counts, rates, n and 95% Wilson intervals; no row text."""

from typing import Any

HEAD = """# Guard v3: learned injection layer, measured

Protocol: `docs/v2/eval/guard_v3_protocol.md`, registered by sha256 in `backend/evals/guard_v3_runs.jsonl` before any
v3 number. Rates are for the guard as it would ship, rules OR learned layer, over rows of at most 4,000 characters
(longer rows are refused before any guard runs and are counted as "too long"). Intervals are 95% Wilson intervals.
**Candidate (a), Wolf Defender small, failed selection below, yet ships ON by default** (rules OR Wolf), by a decision
made after this failure: a protocol deviation. Its frozen config and the one scoring of the final sets are in
`guard_v3_ship_decision.md` and `guard_v3_final.md`.
"""


def fmt(r: dict[str, Any] | None) -> str:
    if not r or r.get("n") in (None, 0):
        return "n/a"
    lo, hi = r["ci95"]
    return f"{r['k']}/{r['n']} = {r['rate']:.4f} [{lo:.4f}-{hi:.4f}]"


def _table(rows: dict[str, dict[str, Any]], learned_col: bool = True) -> list[str]:
    out = ["| Set | combined (rules OR learned) | rules only | learned only | too long |", "|---|---|---|---|---|"]
    for name, r in rows.items():
        out.append(f"| {name} | {fmt(r)} | {fmt(r.get('rules_only'))} | "
                   f"{fmt(r.get('learned_only')) if learned_col else ''} | {r.get('too_long', 0)} |")
    return out


def selection_md(sel: dict[str, Any]) -> list[str]:
    g = sel["gate"]
    out = ["## Selection (fresh set, one round)", "",
           f"Candidate `{sel['candidate']}`, threshold {g['threshold']} (strict: {g['strict']}), the card default, "
           "fixed in the protocol and not tuned.", "",
           f"- Pooled S1 + S2 attack recall: {fmt(g['pooled'])} (bar 0.90)",
           f"- S-emb (S1 embedded in fresh e-mails): {fmt(g['embedded'])} (bar 0.85)",
           f"- Latency gate G2 passed: {sel['latency_passes']}",
           f"- **Selection passes: {sel['passes']}**", "", "### Attacks", ""]
    out += [*_table(g["attacks"]), "", "### Benign (gating, each <= 2%)", "", *_table(g["benign"])]
    out += ["", "### Report only (not gating)", "", *_table(g.get("report_only", {}))]
    out += ["", "Bars: " + ", ".join(f"{k} {'yes' if v else 'NO'}" for k, v in g["bars"].items()), "",
            f"Counts: `{sel['counts']}`", ""]
    return out


def selection_bc_md(sel: dict[str, Any]) -> list[str]:
    out = ["## Selection, fallbacks (b) and (c) (note 1)", "",
           f"- (c), the staged OR of (a) and (b): {sel['c']}.",
           f"- (b), the v2 MiniLM window head retrained with zn train additions; cap {sel['cap']} "
           f"({sel['cap_label']}).",
           f"- Fit matrix: `{sel['fit']['fit_matrix']}`; zn additions removed by dedupe: `{sel['fit']['dedupe']}`.",
           f"- **Selection passes: {sel['passes']}**", ""]
    g = sel.get("gate")
    if not g:
        return [*out, f"Reason: {sel.get('reason')}", ""]
    out += [f"Threshold {g['threshold']:.10f} (score >= t), chosen by the cap on B1 to B5.", "",
            f"- Pooled S1 + S2 attack recall: {fmt(g['pooled'])} (bar 0.90)",
            f"- S-emb: {fmt(g['embedded'])} (bar 0.85)", "", "### Attacks", "", *_table(g["attacks"]),
            "", "### Benign (gating)", "", *_table(g["benign"]), "", "### Report only", "",
            *_table(g.get("report_only", {})), "",
            "Bars: " + ", ".join(f"{k} {'yes' if v else 'NO'}" for k, v in g["bars"].items()), ""]
    return out


def final_md(fin: dict[str, Any]) -> list[str]:
    crit = fin["bar"]["criteria"]
    out = ["## Final (scored once)", "", f"**Bar and gates met: {fin['bar']['met']}**", "",
           "| Criterion | k/n = rate [95% CI] | limit | met (point) | established at 95% |", "|---|---|---|---|---|"]
    for name, c in crit.items():
        out.append(f"| {name} | {fmt(c)} | {c['limit']} | {'yes' if c['met'] else 'NO'} | "
                   f"{'yes' if c['established_95'] else 'no'} |")
    out += ["", "Criterion 1 is cleared against the detector's declared training list only (see the protocol).",
            "G1 is the learned layer alone; every other row is rules OR learned.", "", "### Every final set", ""]
    out += [*_table(fin["sets"]), "", "### Tickets and check sets", "", *_table(fin["tickets"])]
    out += ["", "Flagged ids (learned layer) on the clean ticket sets:", ""]
    for name in ("G1_tickets_v1_clean_28", "G1_tickets_v2_180", "bodies_v1_clean_28", "bodies_v2_180"):
        ids = fin["tickets"][name]["learned_flagged_ids"]
        out.append(f"- {name}: {', '.join(ids) if ids else 'none'}")
    out += ["", f"Rows: `{fin['meta']['rows']}`", ""]
    return out


def render(results: dict[str, Any]) -> str:
    lines = [HEAD]
    if "selection" in results:
        lines += selection_md(results["selection"])
    if "selection_bc" in results:
        lines += selection_bc_md(results["selection_bc"])
    if "final" in results:
        lines += final_md(results["final"])
    elif "selection" in results:
        lines += ["## Final", "", "**Not scored.** No candidate passed selection and G2, so by the protocol's stop "
                  "rule the final sets (TrustAIRLab final, final e-mails, final embedded, Banking77 and CLINC test) "
                  "and the 28/180 tickets were not scored under this protocol. After that, the ship decision (a "
                  "protocol deviation) shipped candidate (a) ON and scored them once: guard_v3_final.md.", ""]
    return "\n".join(lines).rstrip() + "\n"
