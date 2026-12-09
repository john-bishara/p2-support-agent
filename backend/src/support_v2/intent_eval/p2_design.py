"""Paid run P2, redesigned after review I7: a plan plus a free comparison. Nothing here calls a model.

(a) In-domain routing: the unchanged v1 classify prompt on the Bitext test split (our seeded split, SYNTHETIC), with
    the Bitext intents mapped to v1's 7 intents (status "fixed": confirmed by John, 2026-12-08).
    Free comparison now: the MiniLM + LR head trained on Bitext train relabelled to the 7 v1 intents, scored on the
    same test rows.
(b) Off-domain rejection only: CLINC's 1,000 out-of-scope test rows plus a seeded, stratified 1,000-row Banking77 test
    sample, scored only as "other" vs "any shop intent".
Cost: input = prompt characters / 3 x INPUT_CORRECTION (the worst real/estimate ratio measured on recorded v1 classify
calls; chars / 3 alone under-counts), output from v1's recorded classify answers; Batch with max_tokens 512.
"""

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from sklearn.model_selection import train_test_split  # type: ignore[import-untyped, unused-ignore]

from support_v2.intent_eval import metrics, models
from support_v2.intent_eval.data import BitextSplit
from support_v2.intent_eval.p2_estimate import BATCH_DISCOUNT, CHARS_PER_TOKEN, price_usd

INPUT_CORRECTION = 1.41  # review: real input tokens were 1.09-1.41x chars/3 on 30 recorded v1 classify calls
BATCH_MAX_TOKENS = 512  # above the largest recorded classify answer (336 tokens)
MARGIN = 1.2
SHOP_INTENTS = ("order_status", "delivery_issue", "return_refund", "product_question", "complaint",
                "b2b_quote_request")


def relabel(labels: Sequence[str], mapping: dict[str, dict[str, Any]]) -> list[str]:
    """Dataset labels -> v1 intents. An unmapped label raises KeyError (never a silent 'other')."""
    return [str(mapping[label]["v1_intent"]) for label in labels]


def stratified_sample(labels: Sequence[str], n: int, seed: int = 42) -> list[int]:
    idx = list(range(len(labels)))
    picked, _ = train_test_split(idx, train_size=n, random_state=seed, stratify=list(labels))
    return sorted(int(i) for i in picked)


def offdomain_score(predicted_v1: Sequence[str]) -> dict[str, Any]:
    said_other = sum(p == "other" for p in predicted_v1)
    wrong = len(predicted_v1) - said_other
    return {"n": len(predicted_v1), "said_other": said_other, "false_shop_intent": wrong,
            "false_shop_intent_rate": round(wrong / len(predicted_v1), 4) if predicted_v1 else None}


def cost(chars_by_set: dict[str, list[int]], out_mean: float, out_p95: float,
         max_tokens: int = BATCH_MAX_TOKENS) -> dict[str, Any]:
    n = sum(len(c) for c in chars_by_set.values())
    raw = sum(math.ceil(c / CHARS_PER_TOKEN) for chars in chars_by_set.values() for c in chars)
    tokens = math.ceil(raw * INPUT_CORRECTION)
    std, high = price_usd(tokens, n * out_mean), price_usd(tokens, n * out_p95)
    worst = price_usd(tokens, n * max_tokens) * BATCH_DISCOUNT
    max_cost = math.ceil(max(worst, high) * MARGIN * 4) / 4  # round up to the next USD 0.25
    return {"n": n, "sets": {k: len(v) for k, v in chars_by_set.items()}, "input_tokens": tokens,
            "input_correction": INPUT_CORRECTION, "standard_usd": std, "batch_usd": std * BATCH_DISCOUNT,
            "standard_usd_high": high, "batch_usd_high": high * BATCH_DISCOUNT, "batch_max_tokens": max_tokens,
            "batch_worst_case_usd": worst, "max_cost_usd": max_cost,
            "max_cost_rule": f"max(Batch worst case at max_tokens {max_tokens}, standard p95) x {MARGIN}, "
                             "rounded up to USD 0.25; a Batch must fit whole under --max-cost"}


def free_comparison(split: BitextSplit, X_train: np.ndarray, X_test: np.ndarray, mapping: dict[str, dict[str, Any]],
                    c_grid: Sequence[float] = models.C_GRID) -> dict[str, Any]:
    """MiniLM + LR trained on Bitext train relabelled to v1's intents; one scoring of the test rows."""
    y_train, y_test = relabel(split.train.labels, mapping), relabel(split.test.labels, mapping)
    fit = models.select_and_fit(models.embedding_logreg, X_train, y_train, c_grid=c_grid)
    pred = [str(p) for p in fit.model.predict(X_test)]
    per = {}
    for intent in sorted(set(y_test)):
        rows = [i for i, y in enumerate(y_test) if y == intent]
        per[intent] = {"n": len(rows), "recall": round(sum(pred[i] == intent for i in rows) / len(rows), 4)}
    shop = [i for i, y in enumerate(y_test) if y != "other"]
    return {**metrics.classification(y_test, pred), "C": fit.c, "per_v1_intent": per,
            "shop_intent_rows": metrics.classification([y_test[i] for i in shop], [pred[i] for i in shop])}
