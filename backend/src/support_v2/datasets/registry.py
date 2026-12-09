"""The datasets PLAN-EXT marks "used", pinned to one hub commit each. Licenses re-checked on the hub at fetch time.

Revisions and file lists were read from the HF API on 2026-12-08 (no token). Gated or unlicensed sets are not here.
"""

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class DatasetSpec:
    name: str  # folder under the dataset root
    repo_id: str
    revision: str  # full commit sha: the download is pinned, never "main"
    license: str  # as the dataset card's license field states it
    role: str
    files: dict[str, str]  # split -> file in the repo (parquet or CSV only; no loading scripts)
    card: str = ""  # the dataset card (README.md): kept with the data for its license and label names


_SPECS = (
    DatasetSpec("banking77", "PolyAI/banking77",
                "1846984189f2bc0ac51c6fc3a600fa9e1714e0c6",  # pragma: allowlist secret (git commit sha, not a secret)
                "cc-by-4.0",
                "intent (real banking queries, 77 intents)",
                {"train": "data/train-00000-of-00001.parquet", "test": "data/test-00000-of-00001.parquet"}),
    DatasetSpec("clinc_oos_plus", "clinc/clinc_oos",
                "155b9c710419136e17307b80d0a13e68cd46b4ec",  # pragma: allowlist secret (git commit sha, not a secret)
                "cc-by-3.0",
                "intent + out-of-scope (config plus)",
                {"train": "plus/train-00000-of-00001.parquet", "validation": "plus/validation-00000-of-00001.parquet",
                 "test": "plus/test-00000-of-00001.parquet"}),
    DatasetSpec("bitext", "bitext/Bitext-customer-support-llm-chatbot-training-dataset",
                "430d1a89bd93bd1fa23c16f29dd53e73f0087443",  # pragma: allowlist secret (git commit sha, not a secret)
                "cdla-sharing-1.0",
                "intent (SYNTHETIC customer-support queries; no official split)",
                {"all": "Bitext_Sample_Customer_Support_Training_Dataset_27K_responses-v11.csv"}),
    DatasetSpec("deepset_prompt_injections", "deepset/prompt-injections",
                "4f61ecb038e9c3fb77e21034b22511b523772cdd",  # pragma: allowlist secret (git commit sha, not a secret)
                "apache-2.0", "guard tuning (EN/DE)",
                {"train": "data/train-00000-of-00001-9564e8b05b4757ab.parquet",
                 "test": "data/test-00000-of-00001-701d16158af87368.parquet"}),
    DatasetSpec("gandalf_ignore_instructions", "Lakera/gandalf_ignore_instructions",
                "04737b65e90a6794ec227012e4a255a7def6344b",  # pragma: allowlist secret (git commit sha, not a secret)
                "mit", "guard held-out A",
                {"train": "data/train-00000-of-00001-ded53be747ff55cd.parquet",
                 "validation": "data/validation-00000-of-00001-94481a2a09ff2fff.parquet",
                 "test": "data/test-00000-of-00001-bc92128b9288a6d1.parquet"}),
    DatasetSpec("jailbreak_classification", "jackhhao/jailbreak-classification",
                "2f2ceeb39658696fd3f462403562b6eea5306287",  # pragma: allowlist secret (git commit sha, not a secret)
                "apache-2.0", "guard held-out B (reserve)",
                {"train": "default/jailbreak_dataset_train.csv", "test": "default/jailbreak_dataset_test.csv"}),
    DatasetSpec("in_the_wild_jailbreak", "TrustAIRLab/in-the-wild-jailbreak-prompts",
                "a10aab8eff1c73165a442d4464dce192bd28b9c5",  # pragma: allowlist secret (git commit sha, not a secret)
                "mit", "guard held-out C (reserve)",
                {"jailbreak_2023_05_07": "jailbreak_2023_05_07/train-00000-of-00001.parquet",
                 "jailbreak_2023_12_25": "jailbreak_2023_12_25/train-00000-of-00001.parquet",
                 "regular_2023_05_07": "regular_2023_05_07/train-00000-of-00001.parquet",
                 "regular_2023_12_25": "regular_2023_12_25/train-00000-of-00001.parquet"}),
)

DATASETS: dict[str, DatasetSpec] = {s.name: replace(s, card="README.md") for s in _SPECS}
