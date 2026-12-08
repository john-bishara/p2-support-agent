"""Measure the semantic cache on the v1 knowledge-base questions (synthetic data) and write docs/v2/eval/cache.json.

Threshold: the setting P2V2_CACHE_COSINE (default 0.94), fixed beforehand and NEVER tuned on heldout.
Embedding variant: three are compared on DEV only (heading+passage, heading only, one entry per sentence); the best
(most dev hits, 0 dev false hits; else the first) is then run ONCE on heldout.
The exact (Redis) cache is excluded: this measures only the FAQ-embedding match.
A false hit = a hit on an unanswerable question, or on a passage other than the labelled `passage_id`.
Needs the fastembed model (~0.22 GB, downloaded on first run). If it is unavailable the script says so and
writes nothing.
"""

import asyncio
import json
import statistics
import sys
import time

from support_v2.cache.embedder import MODEL_NAME, FastEmbedder
from support_v2.cache.faq import load_faq
from support_v2.cache.redis_policy_cache import EmbedMode, PolicyCache, cacheable
from support_v2.core.config import REPO_ROOT

VARIANTS: tuple[EmbedMode, ...] = ("heading_passage", "heading", "sentences")
OUT = REPO_ROOT / "docs" / "v2" / "eval" / "cache.json"


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1)))]


def _range(values: list[float]) -> list[float] | None:
    return [round(min(values), 3), round(max(values), 3)] if values else None


async def measure_split(cache: PolicyCache, questions: list[dict]) -> dict:
    hits = false_hits = misses = not_cacheable = 0
    times: list[float] = []
    correct_top: list[float] = []  # best cosine where the top entry is the labelled passage
    wrong_top: list[float] = []  # answerable question, top entry is another passage
    unanswerable_top: list[float] = []
    details: list[dict] = []
    for q in questions:
        start = time.perf_counter()
        hit = await cache.semantic_lookup(q["question"], q["lang"])
        times.append((time.perf_counter() - start) * 1000)
        best = await cache.best_match(q["question"], q["lang"])
        if best is None:
            not_cacheable += not cacheable(q["question"])
        elif not q["answerable"]:
            unanswerable_top.append(best[1])
        else:
            (correct_top if best[0].id == q["passage_id"] else wrong_top).append(best[1])
        ok = hit is not None and q["answerable"] and hit.faq_id == q["passage_id"]
        hits += hit is not None
        false_hits += hit is not None and not ok
        misses += hit is None and q["answerable"]
        if hit is not None and not ok:
            details.append({"id": q["id"], "question": q["question"], "got": hit.faq_id, "score": round(hit.score, 3)})
    return {
        "n_questions": len(questions),
        "n_answerable": sum(q["answerable"] for q in questions),
        "not_cacheable": not_cacheable,
        "hits": hits,
        "false_hits": false_hits,
        "misses_on_answerable": misses,
        "p50_ms": round(statistics.median(times), 2),
        "p95_ms": round(_percentile(times, 95), 2),
        "top1_correct_passage_cosine_min_max": _range(correct_top),
        "top1_wrong_passage_cosine_min_max": _range(wrong_top),
        "top1_unanswerable_cosine_min_max": _range(unanswerable_top),
        "false_hit_details": details,
    }


def _load(split: str) -> list[dict]:
    path = REPO_ROOT / "fixtures" / "kb_eval" / f"{split}.json"
    return json.loads(path.read_text(encoding="utf-8"))["questions"]


def _pick(dev: dict[str, dict]) -> str:
    """Most dev hits with 0 dev false hits; the first variant (current) if none hits."""
    ok = [v for v in VARIANTS if dev[v]["false_hits"] == 0 and dev[v]["hits"] > 0]
    return max(ok, key=lambda v: dev[v]["hits"]) if ok else VARIANTS[0]


async def main() -> int:
    from support_v2.core.config import load_settings  # needs P2V2_JWT_SECRET only because Settings requires it

    try:
        threshold = load_settings().cache_cosine
    except Exception:  # no JWT secret in this shell: the default is the documented 0.94
        threshold = 0.94
    embedder = FastEmbedder()
    faq = load_faq(REPO_ROOT / "fixtures" / "kb")

    def make(variant: EmbedMode) -> PolicyCache:
        return PolicyCache(None, embedder, faq, threshold=threshold, embed_mode=variant)  # type: ignore[arg-type]

    try:
        await make("heading_passage").semantic_lookup("warm up", "en")  # loads the model
    except Exception as exc:
        print(f"MODEL UNAVAILABLE: {MODEL_NAME} could not be loaded ({type(exc).__name__}: {exc}).")
        print("Nothing measured; docs/v2/eval/cache.json was NOT written.")
        return 1
    dev = {v: await measure_split(make(v), _load("dev")) for v in VARIANTS}
    chosen = _pick(dev)
    heldout = await measure_split(make(chosen), _load("heldout"))  # run once, with the variant chosen on dev
    result = {
        "data": "synthetic (fixtures/kb, fixtures/kb_eval)",
        "model": MODEL_NAME,
        "threshold": threshold,
        "exact_cache_included": False,
        "variant_selection_dev": {v: {k: x for k, x in d.items() if k != "false_hit_details"} for v, d in dev.items()},
        "chosen_variant": chosen,
        "splits": {"dev": dev[chosen], "heldout": heldout},
        "note": (
            f"At threshold {threshold} the semantic tier fires {dev[chosen]['hits']}/{dev[chosen]['n_questions']} "
            f"times on dev and {heldout['hits']}/{heldout['n_questions']} on heldout "
            f"(variant '{chosen}', chosen on dev only); false hits: {dev[chosen]['false_hits']} dev, "
            f"{heldout['false_hits']} heldout."
        ),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
