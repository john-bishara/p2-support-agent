"""Classifiers: majority class, TF-IDF + logistic regression, MiniLM embeddings + logistic regression.

The regularisation C is chosen on a stratified 10% hold-out of the train split, then the model is refit on the whole
train split: test data never takes part in a choice.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from sklearn.dummy import DummyClassifier  # type: ignore[import-untyped, unused-ignore]
from sklearn.feature_extraction.text import TfidfVectorizer  # type: ignore[import-untyped, unused-ignore]
from sklearn.linear_model import LogisticRegression  # type: ignore[import-untyped, unused-ignore]
from sklearn.model_selection import train_test_split  # type: ignore[import-untyped, unused-ignore]
from sklearn.pipeline import make_pipeline  # type: ignore[import-untyped, unused-ignore]

C_GRID = (1.0, 10.0, 100.0)
MAX_ITER = 3000


def embedding_logreg(c: float) -> Any:
    return LogisticRegression(C=c, max_iter=MAX_ITER)


def tfidf_logreg(c: float) -> Any:
    return make_pipeline(TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, min_df=1),
                         LogisticRegression(C=c, max_iter=MAX_ITER))


def majority() -> Any:
    return DummyClassifier(strategy="most_frequent")


@dataclass
class Fit:
    model: Any
    c: float
    holdout_accuracy: dict[float, float]


def select_and_fit(make: Callable[[float], Any], X: Any, y: Sequence[str], seed: int = 0,
                   c_grid: Sequence[float] = C_GRID) -> Fit:
    idx = list(range(len(y)))
    tr, ho = train_test_split(idx, test_size=0.1, random_state=seed, stratify=list(y))
    rows = (lambda ids: [X[i] for i in ids]) if isinstance(X, list) else (lambda ids: X[ids])
    scores = {}
    for c in c_grid:
        model = make(c).fit(rows(tr), [y[i] for i in tr])
        pred = model.predict(rows(ho))
        scores[c] = round(sum(p == y[i] for p, i in zip(pred, ho, strict=True)) / len(ho), 4)
    best = max(c_grid, key=lambda c: (scores[c], -c))  # ties: the stronger regularisation
    return Fit(make(best).fit(X, list(y)), best, scores)
