"""P2 redesign (review I7): plan and free comparison only, no paid call. Offline, synthetic data."""

import json

import numpy as np
import pytest

from support_v2.cache.embedder import HashEmbedder
from support_v2.core.config import REPO_ROOT
from support_v2.intent_eval import data, p2_design

MAPPING = REPO_ROOT / "docs" / "v2" / "eval" / "intent_label_mapping.json"


def test_relabel_uses_the_mapping_and_defaults_to_other() -> None:
    mapping = {"track_order": {"v1_intent": "order_status"}, "get_invoice": {"v1_intent": "other"}}
    assert p2_design.relabel(["track_order", "get_invoice"], mapping) == ["order_status", "other"]
    with pytest.raises(KeyError):
        p2_design.relabel(["unknown_label"], mapping)  # an unmapped label is an error, never silently "other"


def test_offdomain_sample_is_seeded_stratified_and_sized() -> None:
    labels = [f"l{i % 10}" for i in range(500)]
    a = p2_design.stratified_sample(labels, 100, seed=42)
    b = p2_design.stratified_sample(labels, 100, seed=42)
    assert a == b and len(a) == 100 and len(set(a)) == 100
    counts = {lab: sum(labels[i] == lab for i in a) for lab in set(labels)}
    assert set(counts.values()) == {10}


def test_binary_other_vs_shop_scoring() -> None:
    got = p2_design.offdomain_score(["other", "order_status", "other", "complaint"])
    assert got == {"n": 4, "said_other": 2, "false_shop_intent": 2, "false_shop_intent_rate": 0.5}


def test_cost_applies_the_measured_input_correction_and_batch_worst_case() -> None:
    est = p2_design.cost({"s": [300] * 10}, out_mean=20.0, out_p95=100.0, max_tokens=512)
    assert est["input_tokens"] == int(np.ceil(10 * 100 * p2_design.INPUT_CORRECTION))
    std = (est["input_tokens"] * 0.10 + 10 * 20 * 0.50) / 1e6
    assert est["standard_usd"] == pytest.approx(std) and est["batch_usd"] == pytest.approx(std / 2)
    assert est["batch_worst_case_usd"] == pytest.approx((est["input_tokens"] * 0.10 + 10 * 512 * 0.50) / 1e6 / 2)
    assert est["max_cost_usd"] >= est["batch_worst_case_usd"]  # a batch must fit whole under --max-cost


def test_free_comparison_relabels_train_and_scores_per_v1_intent() -> None:
    texts, intents, cats = [], [], []
    for intent in ("track_order", "get_refund", "get_invoice"):
        for i in range(20):
            texts.append(f"{intent.replace('_', ' ')} please now {i}")
            intents.append(intent)
            cats.append("X")
    split = data.bitext_split(texts, intents, cats, seed=42)
    mapping = {"track_order": {"v1_intent": "order_status"}, "get_refund": {"v1_intent": "return_refund"},
               "get_invoice": {"v1_intent": "other"}}
    emb = HashEmbedder()
    got = p2_design.free_comparison(split, emb.embed(split.train.texts), emb.embed(split.test.texts), mapping,
                                    c_grid=(1.0, 10.0))
    assert got["n"] == 12 and set(got["per_v1_intent"]) == {"order_status", "return_refund", "other"}
    assert got["per_v1_intent"]["order_status"]["n"] == 4
    assert got["shop_intent_rows"]["n"] == 8
    assert 0 <= got["accuracy"] <= 1 and 0 <= got["macro_f1"] <= 1


def test_mapping_is_fixed_and_every_in_domain_bitext_entry_is_confirmed() -> None:
    m = json.loads(MAPPING.read_text(encoding="utf-8"))
    assert m["status"] == "fixed"  # John confirmed the mapping (2026-12-08); the P2 runner requires "fixed" (M11)
    in_domain = {k: v for k, v in m["bitext"].items() if v["v1_intent"] != "other"}
    assert in_domain and all(v["status"] == "fixed" for v in in_domain.values())
    assert m["p2_design"]["batch_max_tokens"] == 512
