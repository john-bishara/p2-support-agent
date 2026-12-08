"""E2 orchestration: fit on train, choose on train hold-out / validation, then score each test split once."""

import platform
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import sklearn  # type: ignore[import-untyped, unused-ignore]

from support_v2.cache.embedder import Embedder
from support_v2.intent_eval import data, metrics, models, oos
from support_v2.intent_eval.embed_cache import embed_cached

LABEL = "classifier design trained per dataset, not the shipped LLM router"
OOS = "oos"


def _meta(root: Path, name: str) -> dict[str, Any]:
    m = data.manifest(root / name)
    return {"dataset_id": m["dataset_id"], "revision": m["revision"], "license": m["license"]}


def _fit_all(train: data.Split, X_train: np.ndarray, c_grid: Sequence[float]) -> dict[str, Any]:
    tfidf = models.select_and_fit(models.tfidf_logreg, train.texts, train.labels, c_grid=c_grid)
    emb = models.select_and_fit(models.embedding_logreg, X_train, train.labels, c_grid=c_grid)
    return {"majority": models.majority().fit(X_train, train.labels), "tfidf": tfidf, "emb": emb}


def _predict(fits: dict[str, Any], test: data.Split, X_test: np.ndarray) -> dict[str, list[str]]:
    return {"majority": list(fits["majority"].predict(X_test)),
            "tfidf_logreg": list(fits["tfidf"].model.predict(test.texts)),
            "embedding_logreg": list(fits["emb"].model.predict(X_test))}


def _chosen(fits: dict[str, Any]) -> dict[str, Any]:
    return {"tfidf_logreg": {"C": fits["tfidf"].c, "train_holdout_accuracy": fits["tfidf"].holdout_accuracy},
            "embedding_logreg": {"C": fits["emb"].c, "train_holdout_accuracy": fits["emb"].holdout_accuracy}}


def banking77(root: Path, embedder: Embedder, cache: Path, c_grid: Sequence[float]) -> dict[str, Any]:
    s = data.load_banking77(root)
    X = {k: embed_cached(embedder, v.texts, cache, f"banking77__{k}") for k, v in s.items()}
    fits = _fit_all(s["train"], X["train"], c_grid)
    preds = _predict(fits, s["test"], X["test"])  # the one scoring of the test split
    return {**_meta(root, "banking77"), "splits": {k: len(v.texts) for k, v in s.items()},
            "test_split": "official test", "hyperparameters": _chosen(fits),
            "test": {k: metrics.classification(s["test"].labels, p) for k, p in preds.items()}}


def clinc(root: Path, embedder: Embedder, cache: Path, c_grid: Sequence[float]) -> dict[str, Any]:
    s = data.load_clinc(root)
    X = {k: embed_cached(embedder, v.texts, cache, f"clinc_oos_plus__{k}") for k, v in s.items()}
    fits = _fit_all(s["train"], X["train"], c_grid)  # baselines and config (a): oos as a dedicated class
    ins = [i for i, y in enumerate(s["train"].labels) if y != OOS]
    inscope = models.select_and_fit(models.embedding_logreg, X["train"][ins],
                                    [s["train"].labels[i] for i in ins], c_grid=c_grid)
    val = s["validation"]
    choice = oos.choose(val.labels, list(fits["emb"].model.predict(X["validation"])),
                        inscope.model.predict_proba(X["validation"]), list(inscope.model.classes_), OOS)
    preds = _predict(fits, s["test"], X["test"])
    if choice["config"] == "threshold":
        preds["embedding_logreg"] = oos.apply_threshold(inscope.model.predict_proba(X["test"]),
                                                        list(inscope.model.classes_), choice["threshold"], OOS)
    hyper = _chosen(fits)
    hyper["embedding_logreg_inscope_only"] = {"C": inscope.c, "train_holdout_accuracy": inscope.holdout_accuracy}
    test = {k: {**metrics.oos_report(s["test"].labels, p, OOS),
                "macro_f1_151": metrics.classification(s["test"].labels, p)["macro_f1"]} for k, p in preds.items()}
    return {**_meta(root, "clinc_oos_plus"), "config": "plus", "splits": {k: len(v.texts) for k, v in s.items()},
            "test_split": "official test", "hyperparameters": hyper, "oos_choice": choice,
            "baselines_oos_handling": "dedicated class", "test": test}


def bitext(root: Path, embedder: Embedder, cache: Path, c_grid: Sequence[float]) -> dict[str, Any]:
    full = data.load_bitext(root)
    sp = data.bitext_split(full.texts, full.labels, full.categories, seed=42)
    X = {"train": embed_cached(embedder, sp.train.texts, cache, "bitext__train"),
         "test": embed_cached(embedder, sp.test.texts, cache, "bitext__test")}
    fits = _fit_all(sp.train, X["train"], c_grid)
    preds = _predict(fits, sp.test, X["test"])
    test = {}
    for k, p in preds.items():
        cats = [sp.category_of[i] for i in p]
        test[k] = {**metrics.classification(sp.test.labels, p),
                   "category_accuracy": metrics.classification(sp.test.categories, cats)["accuracy"]}
    return {**_meta(root, "bitext"), "data": "SYNTHETIC (generated) customer-support queries",
            "split": "synthetic, our split: exact duplicates dropped, then seed 42, 80/20 stratified by intent",
            "rows_total": len(full.texts), "duplicates_dropped": sp.duplicates_dropped,
            "splits": {"train": len(sp.train.texts), "test": len(sp.test.texts)},
            "n_intents": len(set(full.labels)), "n_categories": len(set(full.categories)),
            "hyperparameters": _chosen(fits), "test": test}


def evaluate(
    root: Path, embedder: Embedder, cache_dir: Path, c_grid: Sequence[float] = models.C_GRID
) -> dict[str, Any]:
    started = time.perf_counter()
    results: dict[str, Any] = {
        "label": LABEL, "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "embedding_model": str(getattr(embedder, "model_name", type(embedder).__name__)),
        "classifier": f"scikit-learn {sklearn.__version__} LogisticRegression (lbfgs); TF-IDF word 1-2 grams",
        "c_grid": list(c_grid), "python": platform.python_version(), "datasets": {}, "wall_time_s": {},
    }
    for name, fn in (("banking77", banking77), ("clinc_oos_plus", clinc), ("bitext", bitext)):
        t0 = time.perf_counter()
        results["datasets"][name] = fn(root, embedder, cache_dir, c_grid)
        results["wall_time_s"][name] = round(time.perf_counter() - t0, 1)
    results["wall_time_s"]["total"] = round(time.perf_counter() - started, 1)
    return results
