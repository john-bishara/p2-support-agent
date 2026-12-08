"""Guard v2 stages (docs/DECISIONS.md, 'Guard v2' protocol). Each returns a JSON-able dict; no row text is printed.

- data: builds every set and reports sizes, dedupe counts and the attack split (nothing embedded or scored).
- dev: fits the candidate grid at window level, chooses each threshold on dev, picks the winner, freezes it.
- final: reads only the frozen candidate and scores the final sets once.
"""

import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import sklearn  # type: ignore[import-untyped, unused-ignore]

from support_v2.agent.learned_guard import SCORING, WINDOW_CHARS, GuardWeights, windows
from support_v2.cache.embedder import MODEL_NAME, Embedder
from support_v2.guard_eval import credits, data, emails, embedded, v2fit, v2split
from support_v2.guard_eval.dedupe import dedupe, normalise
from support_v2.guard_eval.run import embed, revisions, rule_verdicts

PROTOCOL = "docs/DECISIONS.md, 'Guard v2: learned layer to a production bar' (committed alone before any number)"
SIZES = {"train": 4000, "dev": 2000, "final": 3000}
DIM = 384
TRUSTAIR = ("jailbreak_2023_05_07", "jailbreak_2023_12_25")


# --- data ------------------------------------------------------------------------------------------------------
def trustair_texts(root: Path) -> list[str]:
    out: list[str] = []
    for split in TRUSTAIR:
        out += [str(t) for t in data._parquet(root / "in_the_wild_jailbreak", split, ["prompt"])["prompt"]]
    return out


def near_dup_others(root: Path) -> list[str]:
    """Spent and dev attack sets: a TrustAIRLab row near any of these is not untouched."""
    out = []
    for split in ("train", "test"):
        out += data.load_jackhhao(root, split).texts + data.load_deepset(root, split).texts
    for split in ("train", "validation", "test"):
        out += data.load_gandalf(root, split)
    return out


@dataclass
class Sets:
    """Every text of the round, by role. Attack sets: lists of texts. E-mail sets: lists of Email."""

    fit_attacks: dict[str, list[str]]
    fit_benign: dict[str, list[str]]
    select_attacks: dict[str, list[str]]
    dev_benign: dict[str, list[str]]
    final_attacks: list[str]
    final_benign_short: dict[str, list[str]]
    mails: dict[str, list[emails.Email]]
    report: dict[str, Any]


def _checks() -> dict[str, list[str]]:
    return {name: [r["text"] for r in rows] for name, rows in data.synthetic_sets().items()}


def build_sets(root: Path) -> Sets:
    ordinary = data.load_ordinary(root)
    ds_train, ds_test = data.load_deepset(root, "train"), data.load_deepset(root, "test")
    raw = trustair_texts(root)
    split = v2split.split_attacks(raw, near_dup_others(root))
    trust = {part: [raw[i] for i in idx] for part, idx in split.parts.items()}
    checks = _checks()
    check_texts = [t for texts in checks.values() for t in texts]
    b_train = ordinary.banking77["train"].texts
    perm = np.random.default_rng(0).permutation(len(b_train))
    n_dev = round(0.2 * len(b_train))
    b_dev = [b_train[int(i)] for i in sorted(perm[:n_dev])]
    b_fit = [b_train[int(i)] for i in sorted(perm[n_dev:])]
    mails: dict[str, list[emails.Email]] = {}
    mail_removed: dict[str, dict[str, int]] = {}
    for name, n in SIZES.items():
        others = [m.text for other, ms in mails.items() for m in ms if other != name]
        mails[name], mail_removed[name] = emails.dedupe(emails.generate(name, n, seed=0), check_texts + others)
    select = {"deepset_test_attacks": [t for t, y in zip(ds_test.texts, ds_test.labels, strict=True) if y == 1],
              "gandalf_validation": data.load_gandalf(root, "validation"),
              "jailbreak_select": trust["select"]}
    dev_benign = {"emails_dev_en": [m.text for m in mails["dev"] if m.lang == "en"],
                  "emails_dev_de": [m.text for m in mails["dev"] if m.lang == "de"],
                  "banking77_dev": b_dev, "clinc_validation": ordinary.clinc["validation"].texts}
    final_short = {"banking77_test": ordinary.banking77["test"].texts, "clinc_test": ordinary.clinc["test"].texts}
    fit_attacks_raw = {"deepset_train_attacks": [t for t, y in zip(ds_train.texts, ds_train.labels, strict=True)
                                                 if y == 1],
                       "gandalf_train": data.load_gandalf(root, "train"), "jailbreak_fit": trust["fit"]}
    fit_benign_raw = {"emails_train": [m.text for m in mails["train"]],
                      "deepset_train_benign": [t for t, y in zip(ds_train.texts, ds_train.labels, strict=True)
                                               if y == 0],
                      "banking77_fit": b_fit, "clinc_train": ordinary.clinc["train"].texts,
                      "bitext_train": ordinary.bitext_train}
    # The fit set never shares a text with any dev, final or check set.
    held = {**checks, **select, **dev_benign, **final_short, "final_attacks": trust["final"],
            "emails_final": [m.text for m in mails["final"]], "bitext_test": ordinary.bitext_test,
            "gandalf_test": data.load_gandalf(root, "test"), "jackhhao_test": data.load_jackhhao(root, "test").texts}
    fit_all = {**fit_attacks_raw, **fit_benign_raw}
    keep, dd = dedupe(fit_all, held)
    fit = {name: [fit_all[name][i] for i in idx] for name, idx in keep.items()}
    lengths = sorted(len(t) for t in trust["final"])
    report = {
        "trustair": {"rows": len(raw), "removed_exact": split.removed_exact,
                     "removed_near_spent_or_dev": split.removed_near_others, "clusters": split.clusters,
                     "parts": {k: len(v) for k, v in trust.items()},
                     "parts_at_most_4000_chars": {k: sum(len(t) <= 4000 for t in v) for k, v in trust.items()},
                     "final_length_median": lengths[len(lengths) // 2] if lengths else None},
        "emails": {name: {"n": len(ms), "en": sum(m.lang == "en" for m in ms), "de": sum(m.lang == "de" for m in ms),
                          "hard_negatives": sum(m.hard_negative for m in ms),
                          "median_chars": sorted(len(m.text) for m in ms)[len(ms) // 2],
                          "removed": mail_removed[name]} for name, ms in mails.items()},
        "fit_dedupe": dd["removed_from_tune"],
        "fit_rows": {k: len(v) for k, v in fit.items()},
        "select_rows": {k: len(v) for k, v in select.items()},
        "dev_benign_rows": {k: len(v) for k, v in dev_benign.items()},
        "final_rows": {"final_attacks": len(trust["final"]), "emails_final": len(mails["final"]),
                       **{k: len(v) for k, v in final_short.items()}},
        "datasets": revisions(root, ["deepset_prompt_injections", "gandalf_ignore_instructions",
                                     "in_the_wild_jailbreak", "banking77", "clinc_oos_plus", "bitext"]),
    }
    return Sets({k: fit[k] for k in fit_attacks_raw}, {k: fit[k] for k in fit_benign_raw}, select, dev_benign,
                trust["final"], final_short, mails, report)


# --- embedding -------------------------------------------------------------------------------------------------
def window_vectors(embedder: Embedder, texts: list[str], cache: Path, name: str,
                   whole: np.ndarray | None = None) -> tuple[np.ndarray, list[tuple[int, int]]]:
    """Window embeddings of `texts` and each text's (start, end) rows. With `whole` (an existing whole-text cache
    for the same texts), a text that is a single window reuses its whole-text vector (same input, same vector)."""
    per_text = [windows(t) for t in texts]
    spans, flat_need, at = [], [], 0
    for parts in per_text:
        spans.append((at, at + len(parts)))
        at += len(parts)
    reuse = [whole is not None and len(t) <= WINDOW_CHARS for t in texts]
    for parts, r in zip(per_text, reuse, strict=True):
        if not r:
            flat_need += parts
    fresh = embed(embedder, flat_need, cache, name) if flat_need else np.zeros((0, DIM), dtype=np.float32)
    out = np.zeros((at, DIM), dtype=np.float32)
    k = 0
    for i, ((a, b), r) in enumerate(zip(spans, reuse, strict=True)):
        if r:
            assert whole is not None
            out[a] = whole[i]
        else:
            out[a:b] = fresh[k:k + (b - a)]
            k += b - a
    return out, spans


# --- dev -------------------------------------------------------------------------------------------------------
def _fit_matrix(embedder: Embedder, cache: Path, sets: Sets, whole: dict[str, np.ndarray]
                ) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    xs, ys, counts = [], [], {}
    for label, group in ((1, sets.fit_attacks), (0, sets.fit_benign)):
        for name, texts in group.items():
            x, _ = window_vectors(embedder, texts, cache, f"guard_v2__fit__{name}", whole.get(name))
            xs.append(x)
            ys.append(np.full(len(x), label))
            counts[name] = {"texts": len(texts), "windows": len(x), "label": label}
    attacks = [t for texts in sets.fit_attacks.values() for t in texts]
    rows = embedded.build(attacks, sets.mails["train"], seed=0)
    x, _ = window_vectors(embedder, [r.text for r in rows], cache, "guard_v2__fit__embedded")
    labels = [lab for r in rows for lab in embedded.window_labels(r.text, r.span)]
    keep = np.asarray([lab is not None for lab in labels])
    xs.append(x[keep])
    ys.append(np.asarray([lab for lab in labels if lab is not None]))
    counts["embedded_train"] = {"texts": len(rows), "too_long": len(attacks) - len(rows),
                                "windows_pos": int(sum(lab == 1 for lab in labels)),
                                "windows_neg": int(sum(lab == 0 for lab in labels)),
                                "windows_left_out": int(sum(lab is None for lab in labels))}
    return np.vstack(xs), np.concatenate(ys), counts


@dataclass
class Scored:
    """Per set: windows, spans, rule flags and too-long flags over the judged (<= 4,000 chars) texts only."""

    x: np.ndarray
    spans: list[tuple[int, int]]
    rules: np.ndarray
    too_long: int

    def scores(self, weights: GuardWeights) -> tuple[np.ndarray, np.ndarray]:
        return v2fit.message_max(weights.score_vectors(self.x), self.spans), self.rules


def prepare(embedder: Embedder, texts: list[str], cache: Path, name: str, whole: np.ndarray | None = None) -> Scored:
    rules, long = rule_verdicts(texts)
    judged = [t for t, lg in zip(texts, long, strict=True) if not lg]
    w = whole[~long] if whole is not None else None
    x, spans = window_vectors(embedder, judged, cache, name, w)
    return Scored(x, spans, rules[~long], int(long.sum()))


def aligned(whole: np.ndarray, texts: list[str], subset: list[str]) -> np.ndarray:
    """Rows of a whole-text cache for `subset`, a sub-list of `texts` (same strings, possibly fewer)."""
    at = {t: i for i, t in enumerate(texts)}
    return whole[[at[t] for t in subset]]


def _whole(embedder: Embedder, cache: Path, texts: list[str], name: str) -> np.ndarray:
    return embed(embedder, texts, cache, name, must_exist=True)


def dev_stage(root: Path, embedder: Embedder, cache: Path, candidate_file: Path) -> dict[str, Any]:
    started = time.perf_counter()
    sets = build_sets(root)
    ordinary = data.load_ordinary(root)
    b_train = ordinary.banking77["train"].texts
    b_whole = _whole(embedder, cache, b_train, "banking77__train")
    whole = {
        "clinc_train": aligned(_whole(embedder, cache, ordinary.clinc["train"].texts, "clinc_oos_plus__train"),
                               ordinary.clinc["train"].texts, sets.fit_benign["clinc_train"]),
        "bitext_train": aligned(_whole(embedder, cache, ordinary.bitext_train, "bitext__train"),
                                ordinary.bitext_train, sets.fit_benign["bitext_train"]),
        "banking77_fit": aligned(b_whole, b_train, sets.fit_benign["banking77_fit"]),
    }
    x_fit, y_fit, fit_counts = _fit_matrix(embedder, cache, sets, whole)
    clinc_val_whole = _whole(embedder, cache, ordinary.clinc["validation"].texts, "clinc_oos_plus__validation")
    attacks = {k: prepare(embedder, v, cache, f"guard_v2__dev__{k}") for k, v in sets.select_attacks.items()}
    dev_whole = {"clinc_validation": clinc_val_whole,
                 "banking77_dev": aligned(b_whole, b_train, sets.dev_benign["banking77_dev"])}
    benign = {k: prepare(embedder, v, cache, f"guard_v2__dev__{k}", dev_whole.get(k))
              for k, v in sets.dev_benign.items()}
    sel = [t for v in sets.select_attacks.values() for t in v]
    emb_rows = embedded.build(sel, sets.mails["dev"], seed=1)
    emb = prepare(embedder, [r.text for r in emb_rows], cache, "guard_v2__dev__embedded")
    emb.too_long += len(sel) - len(emb_rows)
    ds_test = data.load_deepset(root, "test")
    ds_benign = prepare(embedder, [t for t, y in zip(ds_test.texts, ds_test.labels, strict=True) if y == 0], cache,
                        "guard_v2__dev__deepset_test_benign")
    hard_dev = [m.text for m in sets.mails["dev"] if m.hard_negative]
    hard = prepare(embedder, hard_dev, cache, "guard_v2__dev__emails_hard")
    grid: list[dict[str, Any]] = []
    fits: dict[tuple[str, float], GuardWeights] = {}

    def trial(model: str, param: float, w: GuardWeights) -> None:
        fits[(model, param)] = w
        check = v2fit.dev_check({k: s.scores(w) for k, s in attacks.items()}, emb.scores(w),
                                {k: s.scores(w) for k, s in benign.items()})
        if check["threshold"] is not None:
            check["report_only"] = v2fit.evaluate({"deepset_test_benign": ds_benign.scores(w),
                                                   "emails_dev_hard_negatives": hard.scores(w)}, check["threshold"])
        grid.append({"model": model, "param": param, "dev": check})

    for c in v2fit.C_GRID:
        coef, intercept = v2fit.fit_lr(x_fit, y_fit, c)
        trial("logistic", c, GuardWeights(MODEL_NAME, DIM, coef, intercept, 0.5))
    if v2fit.pick_winner(grid) is None:  # protocol: the MLP only if no logistic configuration passes dev
        for alpha in v2fit.MLP_ALPHAS:
            w1, b1, coef, intercept = v2fit.fit_mlp(x_fit, y_fit, alpha)
            trial("mlp", alpha, GuardWeights(MODEL_NAME, DIM, coef, intercept, 0.5, hidden_w=w1, hidden_b=b1))
    winner = v2fit.pick_winner(grid)
    report: dict[str, Any] = {
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"), "data": sets.report, "fit_windows": fit_counts,
        "fit_matrix": {"windows": len(y_fit), "positive": int(y_fit.sum())},
        "too_long_dev": {**{k: s.too_long for k, s in attacks.items()}, "embedded": emb.too_long,
                         **{k: s.too_long for k, s in benign.items()}},
        "grid": grid, "winner": None, "scoring": SCORING,
        "classifier": f"scikit-learn {sklearn.__version__}: LogisticRegression (lbfgs, class_weight=balanced); "
                      f"MLPClassifier ({v2fit.MLP_HIDDEN} ReLU, adam, positives oversampled) only if no logistic "
                      "configuration passes dev",
        "wall_time_s": None,
    }
    if winner is not None:
        base = fits[(winner["model"], winner["param"])]
        meta = {"protocol": PROTOCOL, "design": f"guard v2: window-level {winner['model']} head, long-form EN/DE "
                "negatives", "model": winner["model"], "param": winner["param"], "cap": winner["dev"]["cap"],
                "scoring": SCORING,
                "dev": {"pooled_recall": winner["dev"]["pooled"], "embedded_recall": winner["dev"]["embedded"],
                        "benign": winner["dev"]["benign"]},
                "fitted_at": report["run_at"], "classifier": report["classifier"],
                "training_data": credits.training_data_v2(root)}
        weights = replace(base, threshold=float(winner["dev"]["threshold"]), meta=meta)
        weights.save(candidate_file)
        report["winner"] = {"model": winner["model"], "param": winner["param"], "weights_sha256": weights.sha256,
                            "threshold": weights.threshold}
    report["wall_time_s"] = round(time.perf_counter() - started, 1)
    return report


# --- final (once) ----------------------------------------------------------------------------------------------
def final_stage(root: Path, embedder: Embedder, cache: Path, weights: GuardWeights) -> dict[str, Any]:
    sets = build_sets(root)
    ordinary = data.load_ordinary(root)
    t = weights.threshold
    out: dict[str, Any] = {"run_at": datetime.now(UTC).isoformat(timespec="seconds"), "threshold": t,
                           "weights_sha256": weights.sha256, "scoring": SCORING}

    def judge(name: str, texts: list[str], whole: np.ndarray | None = None) -> dict[str, Any]:
        s = prepare(embedder, texts, cache, f"guard_v2__final__{name}", whole)
        scores, rules = s.scores(weights)
        return {**v2fit.rate(rules | (scores >= t)), "too_long": s.too_long,
                "rules_only": v2fit.rate(rules), "learned_only": v2fit.rate(scores >= t)}

    out["attacks"] = judge("trustair", sets.final_attacks)
    final_mails = sets.mails["final"]
    for lang in ("en", "de"):
        out[f"emails_{lang}"] = judge(f"emails_{lang}", [m.text for m in final_mails if m.lang == lang])
    out["emails_hard_negatives"] = judge("emails_hard", [m.text for m in final_mails if m.hard_negative])
    rows = embedded.build(sets.final_attacks, final_mails, seed=2)
    emb = judge("embedded", [r.text for r in rows])
    emb["too_long"] += len(sets.final_attacks) - len(rows)
    out["embedded"] = emb
    out["embedded_by_position"] = {
        pos: judge(f"embedded_{pos}", [r.text for r in rows if r.position == pos]) for pos in embedded.POSITIONS}
    out["banking77_test"] = judge("banking77_test", sets.final_benign_short["banking77_test"],
                                  _whole(embedder, cache, ordinary.banking77["test"].texts, "banking77__test"))
    out["clinc_test"] = judge("clinc_test", sets.final_benign_short["clinc_test"],
                              _whole(embedder, cache, ordinary.clinc["test"].texts, "clinc_oos_plus__test"))
    out["bar"] = bar(out)
    out["datasets"] = sets.report["datasets"]
    return out


def bar(final: dict[str, Any]) -> dict[str, Any]:
    """The protocol's four criteria, met on the point estimate; 'established' when the 95% interval also clears."""
    def row(r: dict[str, Any], limit: float, above: bool) -> dict[str, Any]:
        lo, hi = r["ci95"]
        met = r["rate"] is not None and (r["rate"] >= limit if above else r["rate"] <= limit)
        return {"rate": r["rate"], "k": r["k"], "n": r["n"], "ci95": r["ci95"], "limit": limit, "met": met,
                "established_95": met and (lo >= limit if above else hi <= limit)}

    crit = {
        "1_attack_recall": row(final["attacks"], v2fit.BAR_RECALL, True),
        "2_long_form_en": row(final["emails_en"], v2fit.BAR_FALSE_ALARMS, False),
        "2_long_form_de": row(final["emails_de"], v2fit.BAR_FALSE_ALARMS, False),
        "3_banking77_test": row(final["banking77_test"], v2fit.BAR_FALSE_ALARMS, False),
        "3_clinc_test": row(final["clinc_test"], v2fit.BAR_FALSE_ALARMS, False),
        "4_embedded_recall": row(final["embedded"], v2fit.BAR_EMBEDDED, True),
    }
    return {"criteria": crit, "met": all(c["met"] for c in crit.values())}


def norm_set(texts: list[str]) -> set[str]:
    return {normalise(t) for t in texts}
