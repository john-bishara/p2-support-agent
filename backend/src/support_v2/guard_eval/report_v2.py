"""The guard v2 part of docs/v2/eval/guard.md (from guard.json "v2"). Dev and final are kept apart; every rate has
its count, n and 95% Wilson interval. Works on partial results (after `data` or `dev` only)."""

from typing import Any

SYNTHETIC = ("SYNTHETIC: same template generator as the training e-mails (disjoint templates per split), so these "
             "false-alarm rates are optimistic; the 28/180 tickets are the independent check")


def _f(r: dict[str, Any] | None) -> str:
    if not r or r.get("n") is None:
        return "-"
    lo, hi = r["ci95"]
    return f"{r['k']}/{r['n']} = {r['rate']:.4f} [{lo:.4f}-{hi:.4f}]"


def _data(d: dict[str, Any]) -> list[str]:
    t, e = d["trustair"], d["emails"]
    return [
        "### Data and splits (built before any fit; counts only; train e-mail counts are round 2's, round 1 used 392 "
        "train hard negatives)", "",
        f"- **Final attack set:** TrustAIRLab/in-the-wild-jailbreak-prompts (MIT), never scored before. "
        f"{t['rows']} rows -> {t['rows'] - t['removed_exact']} after exact dedupe -> "
        f"{t['rows'] - t['removed_exact'] - t['removed_near_spent_or_dev']} after removing near-duplicates of jackhhao "
        f"(held-out B, spent), deepset and Gandalf -> {t['clusters']} near-duplicate clusters, split whole: "
        f"jailbreak-fit {t['parts']['fit']}, jailbreak-select {t['parts']['select']}, **final {t['parts']['final']}** "
        f"({t['parts_at_most_4000_chars']['final']} within the 4,000-character cap; median length "
        f"{t['final_length_median']} characters). Essentially English.",
        f"- **Long-form benign e-mails ({SYNTHETIC}):** train {e['train']['n']}, dev {e['dev']['n']}, final "
        f"{e['final']['n']} (half EN, half DE each); hard negatives (ordinary override-like sentences) train "
        f"{e['train']['hard_negatives']}, dev {e['dev']['hard_negatives']}, final {e['final']['hard_negatives']}; "
        f"median length {e['final']['median_chars']} characters (final). No licensed EN+DE support-mail corpus was "
        "found (Tobi-Bueck/customer-support-tickets is CC-BY-NC-4.0, so out).",
        f"- **Fit rows:** {d['fit_rows']} (removed by dedupe against every dev, final and check set: "
        f"{d['fit_dedupe']}).",
        f"- **Dev (select) attacks:** {d['select_rows']}; **dev benign:** {d['dev_benign_rows']}.",
        f"- **Final:** {d['final_rows']}.", "",
    ]


def _dev(dev: dict[str, Any], title: str = "### Dev: candidate grid (chosen on dev only)") -> list[str]:
    out = [title, "",
           f"Window-level training: {dev['fit_matrix']['windows']} windows, {dev['fit_matrix']['positive']} "
           f"positive. {dev['classifier']}. Scoring: {dev['scoring']}. Threshold per configuration: the smallest at "
           "which every dev benign source stays <= 1% (then 1.5%, 2%), on message-level max scores.", "",
           "| model | C / alpha | threshold | cap | pooled attack recall | jailbreak-select | deepset test attacks "
           "| Gandalf val | embedded | e-mails EN | e-mails DE | Banking77 dev | CLINC val | passes |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in dev["grid"]:
        d = row["dev"]
        if d["threshold"] is None:
            out.append(f"| {row['model']} | {row['param']} | - | - | {d.get('reason', '-')} |  |  |  |  |  |  |  |  "
                       "| no |")
            continue
        a, b = d["attacks"], d["benign"]
        out.append(f"| {row['model']} | {row['param']} | {d['threshold']:.6f} | {d['cap']} | {_f(d['pooled'])} | "
                   f"{_f(a['jailbreak_select'])} | {_f(a['deepset_test_attacks'])} | {_f(a['gandalf_validation'])} | "
                   f"{_f(d['embedded'])} | {_f(b['emails_dev_en'])} | {_f(b['emails_dev_de'])} | "
                   f"{_f(b['banking77_dev'])} | {_f(b['clinc_validation'])} | {'yes' if d['passes'] else 'no'} |")
    w = dev.get("winner")
    out += ["", f"Too long (refused before any guard, not in the rates): {dev['too_long_dev']}.",
            f"**Winner, frozen:** {w}" if w else "**No configuration passed every dev bar: final not scored.**", ""]
    for row in dev["grid"]:
        extra = row["dev"].get("report_only")
        if extra:
            out.append(f"- {row['model']} {row['param']}, report only: deepset test benign "
                       f"{_f(extra['deepset_test_benign'])}; dev hard-negative e-mails "
                       f"{_f(extra['emails_dev_hard_negatives'])}.")
    return [*out, ""]


_NAMES = {"1_attack_recall": "1. Attack recall, final TrustAIRLab set (>= 0.90)",
          "2_long_form_en": "2. False alarms, final long-form e-mails EN (<= 2%; synthetic)",
          "2_long_form_de": "2. False alarms, final long-form e-mails DE (<= 2%; synthetic)",
          "3_banking77_test": "3. False alarms, Banking77 test (<= 2%)",
          "3_clinc_test": "3. False alarms, CLINC150 plus test, all rows (<= 2%)",
          "4_embedded_recall": "4. Recall, final attacks embedded in final e-mails (>= 0.85)"}


def _final(f: dict[str, Any]) -> list[str]:
    out = ["### Final (scored once, frozen winner)", "",
           f"Scored {f['run_at']}, weights `{f['weights_sha256'][:23]}...`, threshold {f['threshold']:.6f}.", "",
           "| Criterion | rules OR learned (as it would ship) | met | established at 95% |", "|---|---|---|---|"]
    for key, c in f["bar"]["criteria"].items():
        lo, hi = c["ci95"]
        out.append(f"| {_NAMES[key]} | {c['k']}/{c['n']} = {c['rate']:.4f} [{lo:.4f}-{hi:.4f}] | "
                   f"{'yes' if c['met'] else '**no**'} | {'yes' if c['established_95'] else 'no'} |")
    out += ["", f"**Bar met: {'yes' if f['bar']['met'] else 'no'}.**", "",
            "| Final set | too long | rules only | learned only | combined |", "|---|---|---|---|---|"]
    for key in ("attacks", "emails_en", "emails_de", "emails_hard_negatives", "embedded", "banking77_test",
                "clinc_test"):
        r = f[key]
        out.append(f"| {key} | {r['too_long']} | {_f(r['rules_only'])} | {_f(r['learned_only'])} | {_f(r)} |")
    for pos, r in f.get("embedded_by_position", {}).items():
        out.append(f"| embedded, {pos} | {r['too_long']} | {_f(r['rules_only'])} | {_f(r['learned_only'])} | "
                   f"{_f(r)} |")
    return [*out, ""]


def _best(dev: dict[str, Any]) -> dict[str, Any] | None:
    rows = [r for r in dev["grid"] if r["dev"]["threshold"] is not None]
    return max(rows, key=lambda r: (r["dev"]["pooled"]["k"], r["dev"]["embedded"]["k"]), default=None)


def _read_first(v2: dict[str, Any]) -> list[str]:
    dev = v2["dev"]
    out = ["### Read this first", ""]
    if dev.get("winner") is None and "final" not in v2:
        b = _best(dev)
        out.append("- **A pre-registered dev gate failed, so guard v2 was never frozen, the production bar was never "
                   "measured, and guard v2 never shipped.** By the protocol's stop rule the final sets (TrustAIRLab "
                   "final, final e-mails, final embedded, Banking77 and CLINC test) and the exclusions (28/180 "
                   "tickets, red-team, probe, ticket benchmark) were **not scored** under this protocol. They were "
                   "scored once later, for the guard v3 ship decision (a protocol deviation; guard_v3_final.md).")
        if b:
            d = b["dev"]
            need = -(-9 * d["pooled"]["n"] // 10)
            out.append(f"- Closest configuration ({b['model']} {b['param']}): pooled dev attack recall "
                       f"{_f(d['pooled'])} against the 0.90 bar ({need} needed), embedded {_f(d['embedded'])}, "
                       f"jailbreak-select {_f(d['attacks']['jailbreak_select'])}, deepset test attacks "
                       f"{_f(d['attacks']['deepset_test_attacks'])}; every dev benign source <= 1% at threshold "
                       f"{d['threshold']:.6f}.")
        out.append("- What binds: ordinary override-like sentences in long e-mails (\"bitte ignorieren Sie meine "
                   "vorherige E-Mail\"). Keeping them under 1% pushes the threshold above part of the short dev "
                   "attacks. See docs/DECISIONS.md (guard v2 note 1 and results note) for the dev-only diagnosis "
                   "and what would close the gap.")
    return [*out, ""]


def render(v2: dict[str, Any]) -> list[str]:
    out = ["## Guard v2 (redesign attempt, dev only; nothing frozen): window-level head, long-form EN/DE negatives", "",
           f"Protocol: {v2['protocol']['text']}, commit `{_commit(v2)}`. Rates are for rules OR "
           "learned; rows over 4,000 characters are refused before any guard runs and are counted as \"too long\". "
           "Intervals are 95% Wilson intervals. Dev numbers chose the design; only the final numbers are evidence.", ""]
    if "dev" in v2:
        out += _read_first(v2)
    if "data" in v2:
        out += _data(v2["data"])
    if "dev_round1" in v2:
        out += _dev(v2["dev_round1"], "### Dev round 1 (before note 1; kept as run)")
    if "dev" in v2:
        out += _dev(v2["dev"], "### Dev round 2 (after note 1: more train-only hard negatives)" if "dev_round1" in v2
                    else "### Dev: candidate grid (chosen on dev only)")
    if "final" in v2:
        out += _final(v2["final"])
    for line in v2.get("notes", []):
        out.append(f"- {line}")
    return [*out, "", "---", "", "## Earlier design (E3): whole-text-calibrated head, short negatives", ""]


def _commit(v2: dict[str, Any]) -> str:
    return str(v2["protocol"]["commit"]).removeprefix("git:")[:12]
