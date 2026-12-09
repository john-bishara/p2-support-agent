"""Checks against the real downloaded datasets (PLAN-EXT E1/E2). Marked `datasets`: deselected by default, and
skipped when G:/datasets/p2 (or P2V2_DATASETS_DIR) is absent, e.g. in CI. Row text is never printed."""

import json

import pytest

from support_v2.core.config import REPO_ROOT
from support_v2.datasets import fetch, paths
from support_v2.datasets.registry import DATASETS
from support_v2.intent_eval import data

ROOT = paths.data_root()
pytestmark = [pytest.mark.datasets, pytest.mark.skipif(not paths.available(ROOT), reason=f"{ROOT} not present")]

PLAN_ROWS = {"banking77": {"train": 10003, "test": 3080}, "clinc_oos_plus": {"train": 15250, "validation": 3100,
                                                                             "test": 5500}}


@pytest.mark.parametrize("name", sorted(DATASETS))
def test_manifest_matches_the_pinned_spec_and_the_files(name: str) -> None:
    spec = DATASETS[name]
    m = fetch.load_manifest(ROOT / name)
    assert (m["dataset_id"], m["revision"], m["license"]) == (spec.repo_id, spec.revision, spec.license)
    assert set(m["rows"]) == set(spec.files) and all(n > 0 for n in m["rows"].values())
    assert fetch.verify(ROOT / name) == []


def test_row_counts_match_the_plan() -> None:
    for name, rows in PLAN_ROWS.items():
        assert fetch.load_manifest(ROOT / name)["rows"] == rows


def test_loaders_return_every_row_with_a_named_label() -> None:
    b77, clinc = data.load_banking77(ROOT), data.load_clinc(ROOT)
    assert {k: len(v.texts) for k, v in b77.items()} == PLAN_ROWS["banking77"]
    assert len(set(b77["train"].labels)) == 77
    assert sum(y == "oos" for y in clinc["test"].labels) == 1000 and len(set(clinc["train"].labels)) == 151
    bitext = data.load_bitext(ROOT)
    assert len(bitext.texts) == fetch.load_manifest(ROOT / "bitext")["rows"]["all"]
    assert len(set(bitext.labels)) == 27 and len(set(bitext.categories)) == 11


def test_label_mapping_covers_the_real_label_names() -> None:
    mapping = json.loads((REPO_ROOT / "docs" / "v2" / "eval" / "intent_label_mapping.json").read_text(encoding="utf-8"))
    assert set(mapping["banking77"]) == set(fetch.load_manifest(ROOT / "banking77")["class_labels"]["label"])
    assert set(mapping["clinc_oos_plus"]) == set(fetch.load_manifest(ROOT / "clinc_oos_plus")["class_labels"]["intent"])
    assert set(mapping["bitext"]) == set(data.load_bitext(ROOT).labels)


def test_intent_report_matches_the_data() -> None:
    path = REPO_ROOT / "docs" / "v2" / "eval" / "intent.json"
    if not path.exists():
        pytest.skip("run backend/evals/intent_eval.py first")
    results = json.loads(path.read_text(encoding="utf-8"))
    d = results["datasets"]
    assert d["banking77"]["test"]["embedding_logreg"]["n"] == 3080
    assert d["clinc_oos_plus"]["test"]["embedding_logreg"]["n"] == 5500
    assert d["banking77"]["revision"] == DATASETS["banking77"].revision
    assert results["p2_estimate"]["total"]["n"] == 3080 + 5500
