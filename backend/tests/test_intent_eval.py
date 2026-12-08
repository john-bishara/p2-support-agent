"""E2 intent/routing evaluation, offline: tiny synthetic datasets in tmp_path, the hashing embedder, no G: drive."""

import json
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from support_agent.config import INTENTS
from support_agent.pipeline import CLASSIFY_SYSTEM

from support_v2.cache.embedder import HashEmbedder
from support_v2.core.config import REPO_ROOT
from support_v2.intent_eval import data, embed_cache, metrics, models, oos, p2_estimate, report, run

LABEL = "classifier design trained per dataset, not the shipped LLM router"
MAPPING = REPO_ROOT / "docs" / "v2" / "eval" / "intent_label_mapping.json"

# ---- metrics ----


def test_classification_metrics() -> None:
    got = metrics.classification(["a", "a", "b", "b"], ["a", "b", "b", "b"])
    assert got["n"] == 4 and got["accuracy"] == 0.75
    assert got["macro_f1"] == pytest.approx((2 / 3 + 0.8) / 2, abs=1e-4)  # reported to 4 decimals


def test_oos_metrics_by_hand() -> None:
    y_true = ["x", "x", "y", "oos", "oos", "oos"]
    y_pred = ["x", "oos", "y", "oos", "oos", "x"]
    got = metrics.oos_report(y_true, y_pred, "oos")
    assert got["n"] == 6 and got["n_in_scope"] == 3 and got["n_oos"] == 3
    assert got["in_scope_accuracy"] == pytest.approx(2 / 3, abs=1e-4)
    assert got["oos_recall"] == pytest.approx(2 / 3, abs=1e-4)
    assert got["oos_precision"] == pytest.approx(2 / 3, abs=1e-4)
    assert got["overall_accuracy"] == pytest.approx(4 / 6, abs=1e-4)


# ---- out-of-scope handling ----


def test_threshold_turns_low_confidence_into_oos() -> None:
    probs = np.array([[0.9, 0.1], [0.55, 0.45]])
    assert oos.apply_threshold(probs, ["a", "b"], 0.6, "oos") == ["a", "oos"]


def test_choose_oos_takes_the_better_validation_score_and_ties_go_to_the_dedicated_class() -> None:
    y_val = ["a", "b", "oos", "oos"]
    dedicated = ["a", "b", "a", "b"]  # in-scope 1.0, oos recall 0.0 -> 0.5
    probs = np.array([[0.9, 0.1], [0.2, 0.8], [0.5, 0.5], [0.45, 0.55]])  # low max prob on the oos rows
    choice = oos.choose(y_val, dedicated, probs, ["a", "b"], "oos")
    assert choice["config"] == "threshold" and 0.55 < choice["threshold"] <= 0.8
    assert choice["validation"]["threshold"]["criterion"] == 1.0
    same = oos.choose(y_val, ["a", "b", "oos", "oos"], probs, ["a", "b"], "oos")
    assert same["config"] == "dedicated_class"  # 1.0 vs 1.0: the simpler config wins


# ---- Bitext: dedup, then a seeded split stratified by intent ----


def _bitext_rows() -> tuple[list[str], list[str], list[str]]:
    texts, intents, cats = [], [], []
    for intent, cat in (("track_order", "ORDER"), ("get_refund", "REFUND"), ("complaint", "FEEDBACK")):
        for i in range(10):
            texts.append(f"{intent} request number {i}")
            intents.append(intent)
            cats.append(cat)
    texts.append("Track_Order request number 0 ")  # duplicate after strip + lower
    intents.append("track_order")
    cats.append("ORDER")
    return texts, intents, cats


def test_bitext_split_dedups_stratifies_and_is_seeded() -> None:
    texts, intents, cats = _bitext_rows()
    a = data.bitext_split(texts, intents, cats, seed=42)
    b = data.bitext_split(texts, intents, cats, seed=42)
    assert a.train.texts == b.train.texts and a.test.texts == b.test.texts
    assert a.duplicates_dropped == 1
    assert len(a.test.texts) == 6 and sorted(set(a.test.labels)) == ["complaint", "get_refund", "track_order"]
    assert not set(a.train.texts) & set(a.test.texts)
    assert a.category_of == {"track_order": "ORDER", "get_refund": "REFUND", "complaint": "FEEDBACK"}


# ---- model selection on train only ----


def test_select_and_fit_picks_c_on_a_train_holdout() -> None:
    texts = [f"{w} {i}" for w in ("refund money back", "where is parcel", "cancel my order") for i in range(20)]
    labels = [w.split()[0] for w in ("refund", "where", "cancel") for _ in range(20)]
    X = HashEmbedder().embed(texts)
    fit = models.select_and_fit(models.embedding_logreg, X, labels, seed=0)
    assert fit.c in models.C_GRID and set(fit.holdout_accuracy) == set(models.C_GRID)
    best = max(fit.holdout_accuracy.values())
    assert fit.holdout_accuracy[fit.c] == best  # the chosen C is the best on the hold-out
    assert fit.c == min(c for c, acc in fit.holdout_accuracy.items() if acc == best)  # ties: stronger regularisation
    assert list(fit.model.predict(X[:1])) == ["refund"]


# ---- embedding cache on disk ----


class CountingEmbedder(HashEmbedder):
    model_name = "counting-test-model"

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def embed(self, texts: list[str]) -> np.ndarray:
        self.calls += 1
        return super().embed(texts)


def test_embedding_cache_reuses_and_invalidates(tmp_path: Path) -> None:
    emb = CountingEmbedder()
    first = embed_cache.embed_cached(emb, ["a b", "c d"], tmp_path, "toy__train")
    again = embed_cache.embed_cached(emb, ["a b", "c d"], tmp_path, "toy__train")
    assert emb.calls == 1 and np.array_equal(first, again)
    embed_cache.embed_cached(emb, ["a b", "changed"], tmp_path, "toy__train")
    assert emb.calls == 2


# ---- P2 estimate: the unchanged v1 classify prompt ----


def test_p2_prompt_is_v1s_classify_prompt_with_an_empty_subject() -> None:
    system, user = p2_estimate.render("my card has not arrived", known_names=[])
    assert system == CLASSIFY_SYSTEM
    assert user == "Subject: \n\nmy card has not arrived"


def test_p2_cost_formula() -> None:
    est = p2_estimate.cost({"t": [300] * 10}, out_tokens_mean=20.0, out_tokens_high=100.0)
    t = est["sets"]["t"]
    assert t["n"] == 10 and t["input_tokens"] == 10 * 100
    std = (1000 * 0.10 + 10 * 20 * 0.50) / 1e6
    assert est["total"]["standard_usd"] == pytest.approx(std)
    assert est["total"]["batch_usd"] == pytest.approx(std / 2)
    assert est["total"]["standard_usd_high"] == pytest.approx((1000 * 0.10 + 10 * 100 * 0.50) / 1e6)


# ---- the label mapping proposal (P2 precondition) ----


def test_label_mapping_is_complete_and_uses_v1_intents_only() -> None:
    m = json.loads(MAPPING.read_text(encoding="utf-8"))
    assert m["status"].startswith(("proposed", "fixed"))  # John fixing it must not break this test (review M11)
    assert len(m["banking77"]) == 77 and len(m["clinc_oos_plus"]) == 151
    for name in ("banking77", "clinc_oos_plus", "bitext"):
        for label, entry in m[name].items():
            assert entry["v1_intent"] in INTENTS, (name, label)
            assert entry["basis"] in {"clear", "judgement", "default other"}
    assert m["clinc_oos_plus"]["oos"]["v1_intent"] == "other"


# ---- end to end on tiny synthetic datasets ----

WORDS = {
    "card_arrival": "card arrive post mail",
    "request_refund": "refund money back return",
    "exchange_rate": "exchange rate currency euro",
}


def _write_parquet(path: Path, texts: list[str], labels: list[int], label_col: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"text": texts, label_col: labels}), path)


def _toy_root(tmp_path: Path) -> Path:
    root = tmp_path / "p2"
    names = list(WORDS)
    rows = lambda k, n: ([f"{WORDS[name]} {k} {i}" for name in names for i in range(n)],  # noqa: E731
                         [j for j in range(len(names)) for _ in range(n)])
    for split, n in (("train", 12), ("test", 4)):
        _write_parquet(root / "banking77" / "files" / f"{split}.parquet", *rows(split, n), "label")
    (root / "banking77" / "MANIFEST.json").write_text(json.dumps({
        "dataset_id": "PolyAI/banking77", "revision": "r" * 40, "license": "cc-by-4.0",
        "files": [{"split": s, "local_path": f"files/{s}.parquet"} for s in ("train", "test")],
        "rows": {"train": 36, "test": 12}, "class_labels": {"label": names}}), encoding="utf-8")
    clinc_names = [*names, "oos"]
    for split, n in (("train", 12), ("validation", 4), ("test", 4)):
        texts, labels = rows(split, n)
        texts += [f"weather sunny tomorrow {split} {i}" for i in range(n)]
        labels += [3] * n
        _write_parquet(root / "clinc_oos_plus" / "files" / f"{split}.parquet", texts, labels, "intent")
    (root / "clinc_oos_plus" / "MANIFEST.json").write_text(json.dumps({
        "dataset_id": "clinc/clinc_oos", "revision": "c" * 40, "license": "cc-by-3.0",
        "files": [{"split": s, "local_path": f"files/{s}.parquet"} for s in ("train", "validation", "test")],
        "rows": {}, "class_labels": {"intent": clinc_names}}), encoding="utf-8")
    import csv

    (root / "bitext" / "files").mkdir(parents=True)
    with (root / "bitext" / "files" / "b.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["flags", "instruction", "category", "intent", "response"])
        for intent, cat in (("track_order", "ORDER"), ("get_refund", "REFUND"), ("cancel_order", "ORDER")):
            for i in range(10):
                w.writerow(["B", f"{intent.replace('_', ' ')} please {i}", cat, intent, "resp"])
    (root / "bitext" / "MANIFEST.json").write_text(json.dumps({
        "dataset_id": "bitext/x", "revision": "b" * 40, "license": "cdla-sharing-1.0",
        "files": [{"split": "all", "local_path": "files/b.csv"}], "rows": {"all": 30}, "class_labels": {}}),
        encoding="utf-8")
    return root


def test_end_to_end_on_toy_data_writes_labelled_reports(tmp_path: Path) -> None:
    root = _toy_root(tmp_path)
    results = run.evaluate(root, HashEmbedder(), cache_dir=tmp_path / "emb", c_grid=(1.0, 10.0))
    assert results["label"] == LABEL
    b77 = results["datasets"]["banking77"]
    assert b77["test"]["embedding_logreg"]["n"] == 12 and b77["revision"] == "r" * 40
    assert set(b77["test"]) == {"majority", "tfidf_logreg", "embedding_logreg"}
    clinc = results["datasets"]["clinc_oos_plus"]
    assert clinc["oos_choice"]["config"] in {"dedicated_class", "threshold"}
    assert clinc["test"]["embedding_logreg"]["n"] == 16 and "oos_recall" in clinc["test"]["embedding_logreg"]
    bitext = results["datasets"]["bitext"]
    assert bitext["split"].startswith("synthetic, our split")
    assert "category_accuracy" in bitext["test"]["embedding_logreg"]
    out = tmp_path / "out"
    report.write(results, out)
    md = (out / "intent.md").read_text(encoding="utf-8")
    assert LABEL in md and "n = 12" in md and "r" * 40 in md and "wall time" in md.lower()
    assert json.loads((out / "intent.json").read_text(encoding="utf-8"))["label"] == LABEL


def test_the_chosen_threshold_is_applied_to_the_test_predictions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review M12: a threshold chosen on validation but not applied to test must fail this test."""
    root = _toy_root(tmp_path)
    forced = {"config": "threshold", "threshold": 0.999, "criterion": "forced", "validation": {
        "dedicated_class": {"criterion": 0.0}, "threshold": {"criterion": 1.0, "threshold": 0.999}}}
    monkeypatch.setattr(oos, "choose", lambda *a, **k: forced)
    got = run.clinc(root, HashEmbedder(), tmp_path / "emb", (1.0,))
    emb = got["test"]["embedding_logreg"]
    assert emb["oos_recall"] == 1.0 and emb["in_scope_rejected_as_oos"] == 1.0  # every row below 0.999 -> oos
    assert got["test"]["tfidf_logreg"]["in_scope_rejected_as_oos"] < 1.0  # baselines keep the dedicated class
