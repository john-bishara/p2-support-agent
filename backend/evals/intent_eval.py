"""E2: intent and routing classifiers on Banking77, CLINC150 `plus` and Bitext (free, offline, no model calls).

A classifier design trained per dataset (MiniLM embeddings + logistic regression, with majority and TF-IDF
baselines), NOT the shipped LLM router. Also estimates paid run P2 from the real v1 classify prompt sizes. Reads
G:/datasets/p2 (fetch it first with backend/evals/datasets/fetch.py); model and embedding caches stay on G:.
Writes docs/v2/eval/intent.json and intent.md. Prints numbers only, never row text.
    uv run --project backend python -I backend/evals/intent_eval.py [--render-only | --p2-design]
--render-only re-writes intent.md (and the model artifact fields) from the existing intent.json: nothing is re-scored.
--p2-design adds the P2 redesign (review I7) to intent.json: its cost estimate and the free comparison (the embedding
head trained on Bitext train relabelled to v1's 7 intents, scored once on the Bitext test split). No model call.
"""

import json
import os
import sys
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from typing import Any

from support_v2.datasets import paths

paths.use_dataset_caches()  # before fastembed / huggingface_hub are imported

from support_v2.cache.embedder import MODEL_NAME, FastEmbedder  # noqa: E402
from support_v2.core.config import REPO_ROOT  # noqa: E402
from support_v2.datasets.fetch import verify  # noqa: E402
from support_v2.intent_eval import data, p2_design, p2_estimate, report, run  # noqa: E402
from support_v2.intent_eval.embed_cache import embed_cached  # noqa: E402

OUT = REPO_ROOT / "docs" / "v2" / "eval"
MAPPING = OUT / "intent_label_mapping.json"
USED = ("banking77", "clinc_oos_plus", "bitext")


def _mapping_rows(tests: dict[str, list[str]]) -> dict[str, dict[str, int]]:
    mapping = json.loads(MAPPING.read_text(encoding="utf-8"))
    return {ds: dict(Counter(mapping[ds][label]["v1_intent"] for label in labels).most_common())
            for ds, labels in tests.items()}


def embedding_artifact() -> dict[str, Any]:
    """Which model build fastembed actually ran: its hub repo and the snapshot sha in the G: cache."""
    cache = Path(os.environ["FASTEMBED_CACHE_PATH"])
    out: dict[str, Any] = {"fastembed_version": version("fastembed"), "cache": str(cache)}
    for folder in sorted(cache.glob("models--*")):
        ref = folder / "refs" / "main"
        out["hub_repo"] = folder.name.removeprefix("models--").replace("--", "/")
        out["snapshot_sha"] = ref.read_text(encoding="utf-8").strip() if ref.is_file() else None
    return out


def render_only() -> int:
    results = json.loads((OUT / "intent.json").read_text(encoding="utf-8"))
    results["embedding_artifact"] = embedding_artifact()
    report.write(results, OUT)
    print("re-wrote docs/v2/eval/intent.json and .md from the existing results (nothing re-scored)")
    return 0


def p2_redesign() -> int:
    root = paths.data_root()
    if not paths.available(root) or any(verify(root / name) for name in USED):
        print(f"{root} is missing or changed: nothing was written.", file=sys.stderr)
        return 1
    results = json.loads((OUT / "intent.json").read_text(encoding="utf-8"))
    mapping = json.loads(MAPPING.read_text(encoding="utf-8"))
    full = data.load_bitext(root)
    split = data.bitext_split(full.texts, full.labels, full.categories, seed=42)
    cache = root / "_cache" / "embeddings" / MODEL_NAME.replace("/", "__")
    emb = FastEmbedder(MODEL_NAME)
    X_train = embed_cached(emb, split.train.texts, cache, "bitext__train")
    X_test = embed_cached(emb, split.test.texts, cache, "bitext__test")
    free = p2_design.free_comparison(split, X_train, X_test, mapping["bitext"])
    clinc = data.load_clinc(root)["test"]
    oos_texts = [t for t, y in zip(clinc.texts, clinc.labels, strict=True) if y == "oos"]
    b77 = data.load_banking77(root)["test"]
    pool = [i for i, y in enumerate(b77.labels) if mapping["banking77"][y]["basis"] == "default other"]
    picked = p2_design.stratified_sample([b77.labels[i] for i in pool], 1000, seed=42)
    b77_texts = [b77.texts[pool[i]] for i in picked]
    names = p2_estimate.known_names(REPO_ROOT / "fixtures")
    outs = sorted(p2_estimate.recorded_output_tokens(REPO_ROOT / "fixtures"))
    mean, p95 = sum(outs) / len(outs), float(outs[int(0.95 * (len(outs) - 1))])
    chars = {"a_bitext_test": p2_estimate.prompt_chars(split.test.texts, names),
             "b_clinc_oos_test": p2_estimate.prompt_chars(oos_texts, names),
             "b_banking77_sample": p2_estimate.prompt_chars(b77_texts, names)}
    results["p2_design"] = {
        "cost": p2_design.cost(chars, mean, p95),
        "part_a_free_comparison": {**free, "what": "MiniLM + LR trained on Bitext train relabelled to v1's 7 intents "
                                   "(fixed mapping, confirmed by John 2026-12-08), scored once on the Bitext test "
                                   "split "
                                   "(SYNTHETIC, our split)"},
        "part_b_sets": {"clinc_oos_test": len(oos_texts), "banking77_sample": len(b77_texts),
                        "banking77_pool_labels": len({b77.labels[i] for i in pool}), "seed": 42},
        "output_tokens_basis": {"n": len(outs), "mean": round(mean, 1), "p95": p95},
    }
    results["p2_estimate"]["superseded"] = "by p2_design (review I7)"
    results["embedding_artifact"] = embedding_artifact()
    report.write(results, OUT)
    c = results["p2_design"]["cost"]
    print(f"P2 redesign n={c['n']}: batch USD {c['batch_usd']:.2f} (mean output), worst case at max_tokens 512 "
          f"USD {c['batch_worst_case_usd']:.2f}, --max-cost USD {c['max_cost_usd']:.2f}")
    print(f"free comparison (Bitext test n={free['n']}): accuracy {free['accuracy']}, macro-F1 {free['macro_f1']}")
    return 0


def main() -> int:
    if sys.argv[1:] == ["--render-only"]:
        return render_only()
    if sys.argv[1:] == ["--p2-design"]:
        return p2_redesign()
    root = paths.data_root()
    if not paths.available(root):
        print(f"{root} is missing: run backend/evals/datasets/fetch.py first. Nothing was written.", file=sys.stderr)
        return 1
    if changed := {name: bad for name in USED if (bad := verify(root / name))}:
        print(f"files differ from MANIFEST.json: {changed}. Nothing was written.", file=sys.stderr)
        return 1
    cache = root / "_cache" / "embeddings" / MODEL_NAME.replace("/", "__")
    results = run.evaluate(root, FastEmbedder(MODEL_NAME), cache)
    b77, clinc = data.load_banking77(root)["test"], data.load_clinc(root)["test"]
    est = p2_estimate.estimate({"banking77_test": b77.texts, "clinc_oos_plus_test": clinc.texts},
                               REPO_ROOT / "fixtures")
    est["mapping_rows"] = _mapping_rows({"banking77": b77.labels, "clinc_oos_plus": clinc.labels})
    results["p2_estimate"] = est
    results["embedding_artifact"] = embedding_artifact()
    report.write(results, OUT)
    d = results["datasets"]
    e = d["banking77"]["test"]["embedding_logreg"]
    c = d["clinc_oos_plus"]["test"]["embedding_logreg"]
    print(f"Banking77 test n={e['n']}: accuracy {e['accuracy']}, macro-F1 {e['macro_f1']}")
    config = d["clinc_oos_plus"]["oos_choice"]["config"]
    print(f"CLINC plus test n={c['n']}: in-scope {c['in_scope_accuracy']}, oos recall {c['oos_recall']}, "
          f"oos precision {c['oos_precision']}, overall {c['overall_accuracy']} ({config})")
    t = est["total"]
    print(f"P2 estimate n={t['n']}: standard USD {t['standard_usd']:.2f}, batch USD {t['batch_usd']:.2f}")
    print(f"wrote docs/v2/eval/intent.json and .md in {results['wall_time_s']['total']:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
