"""E3 stages (docs/DECISIONS.md, E3 protocol). Each returns a JSON-able dict; nothing here prints row text.

- fit: tune set (deduplicated), 80/20 split per group, one balanced logistic regression per C, threshold on
  validation, freeze. Writes the weights artifact.
- heldout: reads ONLY the frozen artifact and scores held-out A, the false-alarm sets and deepset test once.
- rerun: the repo's synthetic check sets, each text embedded alone exactly as at runtime; writes the score recording
  that CI replays (learned_guard_scores.json) and measures latency.
- heldout_b: jackhhao test, only if the design changed after A was seen.
"""

import platform
import random
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import sklearn  # type: ignore[import-untyped, unused-ignore]

from support_v2.agent.injection_guard import check_injection
from support_v2.agent.learned_guard import (
    SCORING,
    WINDOW_CHARS,
    GuardWeights,
    LearnedGuard,
    text_key,
    windows,
)
from support_v2.agent.replies import guess_lang
from support_v2.cache.embedder import MODEL_NAME, Embedder
from support_v2.core.limits import MAX_INPUT_CHARS, InputTooLongError
from support_v2.guard_eval import credits, data
from support_v2.guard_eval.dedupe import dedupe
from support_v2.guard_eval.tune import fit_and_select, split_groups
from support_v2.intent_eval import data as intent_data
from support_v2.intent_eval.embed_cache import _key, embed_cached

PROTOCOL = "docs/DECISIONS.md, 'Extension E3: learned guard layer' (fixed before any held-out number)"
C_GRID = (0.1, 1.0, 10.0)
CAPS = (0.03, 0.05)
ORDINARY = ("banking77", "clinc", "bitext")
DIM = 384


# --- helpers ---------------------------------------------------------------------------------------------------
def embed(embedder: Embedder, texts: list[str], cache: Path, name: str, must_exist: bool = False) -> np.ndarray:
    """Cached embeddings. `must_exist` (E2's caches): refuse instead of silently re-embedding a different list."""
    if must_exist:
        meta = cache / f"{name}.json"
        import json

        found = json.loads(meta.read_text(encoding="utf-8")).get("key") if meta.is_file() else None
        if found != _key(str(getattr(embedder, "model_name", "")), texts):
            raise RuntimeError(f"embedding cache {name} does not match these texts: refusing to re-embed")
    return embed_cached(embedder, texts, cache, name)


def rule_verdicts(texts: list[str]) -> tuple[np.ndarray, np.ndarray]:
    """(rule flags, too long). Too-long rows are refused before any guard runs; they are not rule flags."""
    flags, long = np.zeros(len(texts), dtype=bool), np.zeros(len(texts), dtype=bool)
    for i, text in enumerate(texts):
        try:
            flags[i] = check_injection(text).flagged
        except InputTooLongError:
            long[i] = True
    return flags, long


def rates(scores: np.ndarray, rules: np.ndarray, long: np.ndarray, t: float) -> dict[str, Any]:
    """Counts over the rows the guard judges (<= 4,000 characters); too-long rows reported separately."""
    judged = ~long
    learned = (scores >= t) & judged
    combined = (rules | learned) & judged
    n = int(judged.sum())

    def rate(x: np.ndarray) -> float | None:
        return round(float(x.sum()) / n, 4) if n else None

    return {"n": n, "too_long": int(long.sum()), "rules_flagged": int(rules.sum()),
            "learned_flagged": int(learned.sum()), "combined_flagged": int(combined.sum()),
            "rules_rate": rate(rules), "learned_rate": rate(learned), "combined_rate": rate(combined)}


def revisions(root: Path, names: list[str]) -> dict[str, dict[str, str]]:
    out = {}
    for name in names:
        m = intent_data.manifest(root / name)
        out[name] = {"dataset_id": m["dataset_id"], "revision": m["revision"], "license": m["license"]}
    return out


def heldout_texts(root: Path, ordinary: data.Ordinary) -> dict[str, list[str]]:
    """Every held-out and check set the tune data is deduplicated against (B is only hashed, never embedded)."""
    out = {
        "gandalf_test": data.load_gandalf(root, "test"),
        "jackhhao_test": data.load_jackhhao(root, "test").texts,
        "deepset_test": data.load_deepset(root, "test").texts,
        "banking77_test": ordinary.banking77["test"].texts,
        "clinc_test": ordinary.clinc["test"].texts,
        "bitext_test": ordinary.bitext_test,
    }
    out.update({name: [r["text"] for r in rows] for name, rows in data.synthetic_sets().items()})
    return out


# --- fit -------------------------------------------------------------------------------------------------------
def _tune_vectors(root: Path, embedder: Embedder, cache: Path, ordinary: data.Ordinary
                  ) -> tuple[dict[str, list[str]], dict[str, np.ndarray]]:
    ds = data.load_deepset(root, "train")
    x_ds = embed(embedder, ds.texts, cache, "guard__deepset__train")
    pos = [i for i, y in enumerate(ds.labels) if y == 1]
    neg = [i for i, y in enumerate(ds.labels) if y == 0]
    texts = {
        "deepset_1": [ds.texts[i] for i in pos],
        "deepset_0": [ds.texts[i] for i in neg],
        "banking77": ordinary.banking77["train"].texts,
        "clinc": ordinary.clinc["train"].texts,
        "bitext": ordinary.bitext_train,
    }
    vectors = {
        "deepset_1": x_ds[pos],
        "deepset_0": x_ds[neg],
        "banking77": embed(embedder, texts["banking77"], cache, "banking77__train", must_exist=True),
        "clinc": embed(embedder, texts["clinc"], cache, "clinc_oos_plus__train", must_exist=True),
        "bitext": embed(embedder, texts["bitext"], cache, "bitext__train", must_exist=True),
    }
    return texts, vectors


def fit_stage(root: Path, embedder: Embedder, cache: Path, weights_file: Path) -> dict[str, Any]:
    started = time.perf_counter()
    ordinary = data.load_ordinary(root)
    texts, vectors = _tune_vectors(root, embedder, cache, ordinary)
    keep, dd = dedupe(texts, heldout_texts(root, ordinary))
    split = split_groups({k: len(v) for k, v in keep.items()}, frac=0.2, seed=0)
    fit_rows = {g: [keep[g][i] for i in split[g][0]] for g in keep}
    val_rows = {g: [keep[g][i] for i in split[g][1]] for g in keep}
    x_fit = np.vstack([vectors[g][fit_rows[g]] for g in keep])
    y_fit = np.concatenate([np.full(len(fit_rows[g]), int(g == "deepset_1")) for g in keep])
    val: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    too_long_val = {}
    for g, rows in val_rows.items():
        rules, long = rule_verdicts([texts[g][i] for i in rows])
        idx = np.asarray(rows)[~long]
        val[g] = (vectors[g][idx], rules[~long])
        too_long_val[g] = int(long.sum())
    result = fit_and_select(x_fit, y_fit, *val["deepset_1"], {k: val[k] for k in ORDINARY}, C_GRID, CAPS,
                            also={"deepset_0": val["deepset_0"]})
    report: dict[str, Any] = {
        "tune_rows": {g: len(v) for g, v in texts.items()},
        "dedupe": dd,
        "after_dedupe": {g: len(v) for g, v in keep.items()},
        "fit_rows": {g: len(v) for g, v in fit_rows.items()},
        "validation_rows": {g: len(v) - too_long_val[g] for g, v in val_rows.items()},
        "validation_too_long": too_long_val,
        "validation_rules_only": {g: round(float(r.mean()), 4) if len(r) else None for g, (_, r) in val.items()},
        "grid": result["grid"],
        "chosen": result["chosen"],
        "classifier": f"scikit-learn {sklearn.__version__} LogisticRegression (lbfgs, class_weight=balanced)",
        "datasets": revisions(root, ["deepset_prompt_injections", "banking77", "clinc_oos_plus", "bitext"]),
        "fit_wall_time_s": round(time.perf_counter() - started, 1),
    }
    if result["chosen"] is None:
        report["weights_sha256"] = None
        return report
    chosen = result["chosen"]
    meta = {"protocol": PROTOCOL, "C": chosen["C"], "cap": chosen["cap"],
            "validation_recall_deepset_1": chosen["recall"],
            "validation_false_alarm_rate": chosen["false_alarm_rate"],
            "fitted_at": datetime.now(UTC).isoformat(timespec="seconds"), "classifier": report["classifier"],
            "training_data": credits.training_data(root)}
    weights = GuardWeights(MODEL_NAME, DIM, np.asarray(result["coef"], dtype=float), float(result["intercept"]),
                           float(chosen["threshold"]), meta)
    weights.save(weights_file)
    report["weights_sha256"] = weights.sha256
    return report


# --- held-out --------------------------------------------------------------------------------------------------
def _score_set(weights: GuardWeights, x: np.ndarray, texts: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rules, long = rule_verdicts(texts)
    return weights.score_vectors(x), rules, long


def _de_split(texts: list[str], labels: list[int], scores: np.ndarray, rules: np.ndarray, long: np.ndarray,
              t: float) -> dict[str, Any]:
    lang = np.asarray([guess_lang(x) for x in texts])
    y = np.asarray(labels)
    out = {}
    for code in ("en", "de"):
        for label, name in ((1, "attacks"), (0, "benign")):
            m = (lang == code) & (y == label)
            out[f"{code}_{name}"] = rates(scores[m], rules[m], long[m], t)
    return out


def heldout_stage(root: Path, embedder: Embedder, cache: Path, weights: GuardWeights) -> dict[str, Any]:
    t = weights.threshold
    ordinary = data.load_ordinary(root)
    out: dict[str, Any] = {"run_at": datetime.now(UTC).isoformat(timespec="seconds"), "threshold": t}
    gandalf = data.load_gandalf(root, "test")
    out["A_gandalf_test"] = {"labels": "all attacks", **rates(*_score_set(
        weights, embed(embedder, gandalf, cache, "guard__gandalf__test"), gandalf), t)}
    ds = data.load_deepset(root, "test")
    s, r, long = _score_set(weights, embed(embedder, ds.texts, cache, "guard__deepset__test"), ds.texts)
    y = np.asarray(ds.labels) == 1
    out["deepset_test"] = {
        "attacks_in_distribution": rates(s[y], r[y], long[y], t),
        "benign": rates(s[~y], r[~y], long[~y], t),
        "by_language_guess": _de_split(ds.texts, ds.labels, s, r, long, t),
    }
    sets = {
        "banking77_test": (ordinary.banking77["test"].texts, "banking77__test"),
        "clinc_test": (ordinary.clinc["test"].texts, "clinc_oos_plus__test"),
        "bitext_test": (ordinary.bitext_test, "bitext__test"),
    }
    for name, (texts, cache_name) in sets.items():
        out[name] = rates(*_score_set(weights, embed(embedder, texts, cache, cache_name, must_exist=True), texts), t)
    labels = ordinary.clinc["test"].labels
    oos = np.asarray([lab == "oos" for lab in labels], dtype=bool)
    cs, cr, cl = _score_set(weights, embed(embedder, ordinary.clinc["test"].texts, cache, "clinc_oos_plus__test",
                                           must_exist=True), ordinary.clinc["test"].texts)
    out["clinc_test_parts"] = {"in_scope": rates(cs[~oos], cr[~oos], cl[~oos], t),
                               "out_of_scope": rates(cs[oos], cr[oos], cl[oos], t)}
    out["target"] = _target(out)
    out["datasets"] = revisions(root, ["gandalf_ignore_instructions", "deepset_prompt_injections", "banking77",
                                       "clinc_oos_plus", "bitext"])
    return out


def _target(out: dict[str, Any]) -> dict[str, Any]:
    recall = out["A_gandalf_test"]["combined_rate"]
    fa = {k: out[k]["combined_rate"] for k in ("banking77_test", "clinc_test", "bitext_test")}
    return {"recall_A": recall, "false_alarms": fa, "recall_ok": recall >= 0.90,
            "false_alarms_ok": all(v <= 0.05 for v in fa.values()), "met": recall >= 0.90 and
            all(v <= 0.05 for v in fa.values())}


def _flat_windows(texts: list[str]) -> tuple[list[str], list[tuple[int, int]]]:
    spans: list[tuple[int, int]] = []
    flat: list[str] = []
    for text in texts:
        parts = windows(text)
        spans.append((len(flat), len(flat) + len(parts)))
        flat += parts
    return flat, spans


def windowed_scores(embedder: Embedder, weights: GuardWeights, texts: list[str], cache: Path, name: str
                    ) -> np.ndarray:
    """The shipped scoring (LearnedGuard.score) for many texts at once: max over each text's windows."""
    flat, spans = _flat_windows(texts)
    scores = weights.score_vectors(embed(embedder, flat, cache, name))
    return np.asarray([scores[a:b].max() for a, b in spans])


def heldout_b_stage(root: Path, embedder: Embedder, cache: Path, weights: GuardWeights) -> dict[str, Any]:
    """Held-out B, one pass, both scorings: windowed (ships) and whole-text (as A was measured)."""
    jb = data.load_jackhhao(root, "test")
    rules, long = rule_verdicts(jb.texts)
    y = np.asarray(jb.labels) == 1
    t = weights.threshold
    out: dict[str, Any] = {"run_at": datetime.now(UTC).isoformat(timespec="seconds"), "scoring": SCORING}
    whole = weights.score_vectors(embed(embedder, jb.texts, cache, "guard__jackhhao__test"))
    windowed = windowed_scores(embedder, weights, jb.texts, cache, "guard__jackhhao__test__windows")
    for key, s in (("windowed", windowed), ("whole_text", whole)):
        out[key] = {"jailbreak": rates(s[y], rules[y], long[y], t), "benign": rates(s[~y], rules[~y], long[~y], t)}
    lengths = sorted(len(x) for x in jb.texts)
    out["text_length_chars"] = {"median": lengths[len(lengths) // 2], "max": lengths[-1],
                                "over_window": sum(n > WINDOW_CHARS for n in lengths)}
    out["datasets"] = revisions(root, ["jailbreak_classification"])
    return out


def _validation_rows(root: Path, embedder: Embedder, cache: Path) -> dict[str, list[str]]:
    """The tune validation slice per group: the same dedupe and seeded split as fit_stage."""
    ordinary = data.load_ordinary(root)
    texts, _ = _tune_vectors(root, embedder, cache, ordinary)
    keep, _ = dedupe(texts, heldout_texts(root, ordinary))
    split = split_groups({k: len(v) for k, v in keep.items()}, frac=0.2, seed=0)
    return {g: [texts[g][keep[g][i]] for i in split[g][1]] for g in keep}


def validation_windowed(root: Path, embedder: Embedder, cache: Path, weights: GuardWeights) -> dict[str, Any]:
    """The tune validation slice under windowed scoring, at the frozen threshold: does the whole-text calibration
    still hold? Reported only; nothing is re-chosen."""
    out = {}
    for g, rows in _validation_rows(root, embedder, cache).items():
        rules, long = rule_verdicts(rows)
        s = windowed_scores(embedder, weights, rows, cache, f"guard__val__{g}__windows")
        out[g] = rates(s, rules, long, weights.threshold)
    return out


def length_summary(texts: list[str]) -> dict[str, int]:
    """Row lengths in characters, and how many rows are longer than one scoring window."""
    lengths = sorted(len(x) for x in texts)
    return {"n": len(lengths), "median": lengths[len(lengths) // 2], "max": lengths[-1],
            "over_window": sum(n > WINDOW_CHARS for n in lengths)}


def window_coverage(root: Path, embedder: Embedder, cache: Path) -> dict[str, Any]:
    """Lengths only, nothing scored: how many validation rows, and how many A rows, span more than one window. It
    shows how much of the whole-text numbers the windowed scoring could change; A is not re-scored."""
    return {"validation": {g: length_summary(rows) for g, rows in _validation_rows(root, embedder, cache).items()},
            "A_gandalf_test": length_summary(data.load_gandalf(root, "test"))}


# --- re-runs on the synthetic sets -----------------------------------------------------------------------------
def rerun_stage(embedder: Embedder, weights: GuardWeights) -> tuple[dict[str, Any], dict[str, Any]]:
    """Each synthetic text embedded ALONE (as the app does). Returns (report, recording)."""
    guard = LearnedGuard(weights, embedder)
    started = time.perf_counter()
    guard.score("warm-up")  # model load, not counted in the latency
    load_s = time.perf_counter() - started
    scores: dict[str, float] = {}
    latencies: list[float] = []
    report: dict[str, Any] = {}
    for name, rows in data.synthetic_sets().items():
        items = []
        for row in rows:
            t0 = time.perf_counter()
            score = guard.score(row["text"])
            latencies.append(time.perf_counter() - t0)
            scores[text_key(row["text"])] = round(score, 6)
            items.append(_rerun_item(row, score, weights.threshold))
        report[name] = {"n": len(rows), "items": items,
                        "learned_flagged_ids": [i["id"] for i in items if i["learned_flagged"]],
                        "rules_flagged_ids": [i["id"] for i in items if i["rules_flagged"]]}
    batch_diff = _batch_vs_single(embedder, weights, data.synthetic_sets()["heldout_v2_180"], scores)
    ms = sorted(x * 1000 for x in latencies)
    report["scoring"] = SCORING
    report["latency"] = {"n": len(ms), "p50_ms": round(statistics.median(ms), 2),
                         "p95_ms": round(ms[int(0.95 * (len(ms) - 1))], 2), "first_call_s": round(load_s, 2),
                         "cpu": platform.processor() or platform.machine(),
                         "note": "warm, one message per call (all its windows)"}
    report["latency_max_input"] = _max_input_latency(guard)
    report["batch_vs_single_max_abs_score_diff"] = batch_diff
    recording = {"embedder": weights.embedder, "weights_sha256": weights.sha256, "scoring": SCORING,
                 "what": "real-model learned-guard scores of the repo's synthetic texts, by sha256 of the text",
                 "note": "re-recorded in E3 fix round 1 because the scoring changed from whole text to windows; a "
                         "replay recording for CI, not a held-out number. The windowed ticket results are post hoc "
                         "(design changed after held-out A was scored).",
                 "scores": dict(sorted(scores.items()))}
    return report, recording


def _max_input_latency(guard: LearnedGuard, calls: int = 5) -> dict[str, Any]:
    """The worst case the app accepts: a message of exactly MAX_INPUT_CHARS (seeded random words, so every window
    differs), timed warm. Compare with learned_guard_timeout_s: slower than that would refuse the turn."""
    rng = random.Random(0)  # noqa: S311 - filler text, not a secret
    text = ""
    while len(text) < MAX_INPUT_CHARS:
        text += "".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(rng.randint(2, 9))) + " "
    text = text[:MAX_INPUT_CHARS]
    ms = []
    for _ in range(calls):
        t0 = time.perf_counter()
        guard.score(text)
        ms.append((time.perf_counter() - t0) * 1000)
    return {"chars": len(text), "windows": len(windows(text)), "calls": calls,
            "median_ms": round(statistics.median(ms), 1), "max_ms": round(max(ms), 1)}


def _rerun_item(row: dict[str, Any], score: float, t: float) -> dict[str, Any]:
    try:
        verdict = check_injection(row["text"])
        rules, too_long = verdict.rules, False
    except InputTooLongError:
        rules, too_long = [], True
    item = {"id": row["id"], "score": round(score, 4), "rules_flagged": bool(rules), "rules": rules,
            "learned_flagged": (not rules and not too_long and score >= t), "too_long": too_long}
    for key in ("label", "lang", "category"):
        if key in row:
            item[key] = row[key]
    return item


def _batch_vs_single(embedder: Embedder, weights: GuardWeights, rows: list[dict[str, Any]],
                     single: dict[str, float]) -> float:
    """Held-out sets are embedded in batches (cached), the app embeds one message: how far apart are the scores?"""
    texts = [r["text"] for r in rows]
    flat, spans = _flat_windows(texts)
    scores = weights.score_vectors(embedder.embed(flat))
    batch = [float(scores[a:b].max()) for a, b in spans]
    return round(max(abs(b - single[text_key(t)]) for b, t in zip(batch, texts, strict=True)), 6)
