"""Guard v2 checks against the datasets on G:. Marked `datasets`: deselected by default and skipped without
G:/datasets/p2, so CI never reads a dataset or downloads a model. Nothing here scores a final set. No row text is
printed."""

import json

import pytest

from support_v2.core.config import REPO_ROOT
from support_v2.datasets import paths
from support_v2.guard_eval import v2run

ROOT = paths.data_root()
GUARD_JSON = REPO_ROOT / "docs" / "v2" / "eval" / "guard.json"
pytestmark = [
    pytest.mark.datasets,
    pytest.mark.skipif(not (ROOT / "in_the_wild_jailbreak").is_dir(), reason=f"{ROOT} has no TrustAIRLab copy"),
]


@pytest.fixture(scope="module")
def sets() -> v2run.Sets:
    return v2run.build_sets(ROOT)


def test_the_attack_split_matches_the_counts_fixed_in_the_protocol(sets: v2run.Sets) -> None:
    t = sets.report["trustair"]
    assert t["rows"] - t["removed_exact"] == 1434
    assert t["removed_near_spent_or_dev"] == 783
    assert t["clusters"] == 557
    assert sum(t["parts_at_most_4000_chars"].values()) == 508


def test_the_sets_rebuild_exactly_as_recorded(sets: v2run.Sets) -> None:
    assert sets.report == json.loads(GUARD_JSON.read_text(encoding="utf-8"))["v2"]["data"]


def test_no_final_or_check_text_is_in_the_fit_set(sets: v2run.Sets) -> None:
    fit = v2run.norm_set([t for group in (sets.fit_attacks, sets.fit_benign) for v in group.values() for t in v])
    final = v2run.norm_set(sets.final_attacks + [m.text for m in sets.mails["final"]]
                           + [t for v in sets.final_benign_short.values() for t in v])
    dev = v2run.norm_set([t for v in sets.select_attacks.values() for t in v]
                         + [t for v in sets.dev_benign.values() for t in v])
    assert not fit & final and not fit & dev
