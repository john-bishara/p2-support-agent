"""Who made the data behind the learned guard's weights (review I4). NOTICE at the repo root lists the same."""

from pathlib import Path
from typing import Any

from support_v2.intent_eval import data as intent_data

# (manifest folder, creator / citation, splits used to fit the weights)
TRAINING = (
    ("deepset_prompt_injections", "deepset GmbH", "train (label 0 and 1)"),
    ("banking77", "PolyAI; Casanueva et al. 2020, Efficient Intent Detection with Dual Sentence Encoders", "train"),
    ("clinc_oos_plus", "Clinc; Larson et al. 2019, An Evaluation Dataset for Intent Classification and "
                       "Out-of-Scope Prediction", "train (config plus)"),
    ("bitext", "Bitext Innovations (synthetic, generated data)", "80% train part of our seeded split"),
)


def training_data(root: Path) -> list[dict[str, Any]]:
    out = []
    for folder, creator, splits in TRAINING:
        m = intent_data.manifest(root / folder)
        out.append({"dataset_id": m["dataset_id"], "revision": m["revision"], "license": m["license"],
                    "url": f"https://huggingface.co/datasets/{m['dataset_id']}", "creator": creator,
                    "splits": splits})
    return out
