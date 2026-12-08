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


# Guard v2 (docs/DECISIONS.md, 'Guard v2' protocol): the sets used to fit the v2 weights.
TRAINING_V2 = (
    *TRAINING,
    ("gandalf_ignore_instructions", "Lakera AI", "train"),
    ("in_the_wild_jailbreak", "Shen et al. 2024, \"Do Anything Now\" (CCS'24), TrustAIRLab",
     "jailbreak-fit part of our cluster split (configs jailbreak_2023_05_07 and jailbreak_2023_12_25)"),
)


def training_data_v2(root: Path) -> list[dict[str, Any]]:
    out = []
    for folder, creator, splits in TRAINING_V2:
        m = intent_data.manifest(root / folder)
        out.append({"dataset_id": m["dataset_id"], "revision": m["revision"], "license": m["license"],
                    "url": f"https://huggingface.co/datasets/{m['dataset_id']}", "creator": creator,
                    "splits": splits})
    out.append({"dataset_id": "synthetic EN/DE support e-mails (support_v2/guard_eval/emails.py)",
                "license": "MIT (this repo)", "creator": "this repo, template generator, no LLM",
                "splits": "train partition"})
    return out
