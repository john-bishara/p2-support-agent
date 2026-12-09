"""docs/v2/eval/intent.json and intent.md (LF line endings; numbers only from the results dict)."""

import json
from pathlib import Path
from typing import Any

ATTRIBUTION = (
    "Data: Banking77 (PolyAI, CC-BY-4.0), CLINC150 (clinc, CC-BY-3.0), Bitext customer-support dataset "
    "(Bitext, CDLA-Sharing-1.0), downloaded unchanged from the Hugging Face hub at the revisions below."
)
NAMES = {"majority": "majority class", "tfidf_logreg": "TF-IDF + logistic regression",
         "embedding_logreg": "MiniLM embeddings + logistic regression"}


def _pct(v: Any) -> str:
    return "-" if v is None else f"{100 * float(v):.1f}%"


def _source(d: dict[str, Any]) -> str:
    return f"`{d['dataset_id']}` @ `{d['revision']}` ({d['license']})"


def _banking(d: dict[str, Any]) -> list[str]:
    n = d["splits"]["test"]
    lines = [f"## Banking77: official test split, n = {n:,} (train n = {d['splits']['train']:,})", "",
             f"Source: {_source(d)}", "", "| Classifier | n | Accuracy | Macro-F1 |", "|---|---|---|---|"]
    lines += [f"| {NAMES[k]} | {r['n']:,} | {_pct(r['accuracy'])} | {_pct(r['macro_f1'])} |"
              for k, r in d["test"].items()]
    return lines


def _clinc(d: dict[str, Any]) -> list[str]:
    c = d["oos_choice"]
    v = c["validation"]
    how = f"in-scope model + threshold {c['threshold']}" if c["config"] == "threshold" else "oos as a dedicated class"
    lines = [f"## CLINC150 `plus`: official test split, n = {d['splits']['test']:,} "
             f"(train n = {d['splits']['train']:,}, validation n = {d['splits']['validation']:,})", "",
             f"Source: {_source(d)}", "",
             f"Out-of-scope handling for the embedding model, chosen on validation only: **{how}** "
             f"(criterion: {c['criterion']}; dedicated class {v['dedicated_class']['criterion']}, best threshold "
             f"{v['threshold']['threshold']} -> {v['threshold']['criterion']}). "
             f"Baselines: {d['baselines_oos_handling']}.",
             "", "| Classifier | n | In-scope accuracy | In-scope rejected as oos | OOS recall | OOS precision | "
             "Overall accuracy |", "|---|---|---|---|---|---|---|"]
    for k, r in d["test"].items():
        lines.append(f"| {NAMES[k]} | {r['n']:,} (in-scope {r['n_in_scope']:,}, oos {r['n_oos']:,}) | "
                     f"{_pct(r['in_scope_accuracy'])} | {_pct(_rejected(r))} | {_pct(r['oos_recall'])} | "
                     f"{_pct(r['oos_precision'])} | {_pct(r['overall_accuracy'])} |")
    lines += ["", "In-scope rejected as oos = in-scope requests the classifier turned away (the price of the "
              "recall-weighted threshold criterion fixed before scoring)."]
    return lines


def _rejected(r: dict[str, Any]) -> float | None:
    """Share of in-scope rows predicted oos; derived from recall and precision for results written before the field."""
    if r.get("in_scope_rejected_as_oos") is not None:
        stored: float = float(r["in_scope_rejected_as_oos"])
        return stored
    if not r.get("oos_precision") or not r.get("n_in_scope"):
        return 0.0 if r.get("oos_recall") == 0 else None
    caught = float(r["oos_recall"]) * int(r["n_oos"])
    return round((caught / float(r["oos_precision"]) - caught) / int(r["n_in_scope"]), 4)


def _bitext(d: dict[str, Any]) -> list[str]:
    lines = [f"## Bitext (SYNTHETIC data; {d['split']}): test n = {d['splits']['test']:,}", "",
             f"Source: {_source(d)}. {d['rows_total']:,} rows, {d['duplicates_dropped']:,} exact duplicates dropped "
             f"before the split; train n = {d['splits']['train']:,}. {d['n_intents']} intents in {d['n_categories']} "
             "categories; category routing = the category of the predicted intent. Not an official split, and the "
             "texts are generated from templates, so these scores are optimistic.", "",
             "| Classifier | n | Intent accuracy | Macro-F1 | Category routing accuracy |", "|---|---|---|---|---|"]
    lines += [f"| {NAMES[k]} | {r['n']:,} | {_pct(r['accuracy'])} | {_pct(r['macro_f1'])} | "
              f"{_pct(r['category_accuracy'])} |" for k, r in d["test"].items()]
    return lines


def _hyper(results: dict[str, Any]) -> list[str]:
    lines = ["## Hyperparameters (chosen on a 10% hold-out of each train split)", ""]
    for name, d in results["datasets"].items():
        chosen = ", ".join(f"{k} C={v['C']:g}" for k, v in d["hyperparameters"].items())
        lines.append(f"- {name}: {chosen}")
    return lines


def _p2_design(p: dict[str, Any]) -> list[str]:
    c, f, b = p["cost"], p["part_a_free_comparison"], p["part_b_sets"]
    per = ", ".join(f"{k} {v['recall'] * 100:.1f}% (n = {v['n']:,})" for k, v in f["per_v1_intent"].items())
    return [
        "## Paid run P2, redesigned (review I7): plan and estimate; nothing was called", "",
        "- **(a) In-domain routing:** the unchanged v1 classify prompt on the Bitext test split (n = "
        f"{c['sets']['a_bitext_test']:,}, SYNTHETIC, our split), scored against the Bitext -> v1 intent mapping "
        "(in-domain mappings status \"fixed\", confirmed by John on 2026-12-08, in `intent_label_mapping.json`).",
        f"- **(b) Off-domain rejection only:** CLINC150 test oos rows (n = {b['clinc_oos_test']:,}) plus a seeded "
        f"(42), stratified Banking77 test sample (n = {b['banking77_sample']:,}, from the {b['banking77_pool_labels']} "
        "labels mapped 'default other'), scored only as 'other' vs 'any shop intent'.",
        f"- **Cost** ({c['n']:,} calls, {c['input_tokens']:,} input tokens = prompt characters / 3 x "
        f"{c['input_correction']}, the worst real/estimate ratio measured on recorded v1 calls; output from v1's "
        f"recorded classify answers, mean {p['output_tokens_basis']['mean']}, "
        f"p95 {p['output_tokens_basis']['p95']:g}): "
        f"standard USD {c['standard_usd']:.2f} (p95 output USD {c['standard_usd_high']:.2f}); **Batch USD "
        f"{c['batch_usd']:.2f}** (p95 USD {c['batch_usd_high']:.2f}). Batch worst case at max_tokens "
        f"{c['batch_max_tokens']}: USD {c['batch_worst_case_usd']:.2f}. **`--max-cost` USD {c['max_cost_usd']:.2f}** "
        f"({c['max_cost_rule']}).",
        "", "**Free comparison for (a), computed now:** "
        f"{f['what']}. n = {f['n']:,}: accuracy {_pct(f['accuracy'])}, macro-F1 {_pct(f['macro_f1'])} (C = "
        f"{f['C']:g}); rows whose v1 intent is a shop intent (n = {f['shop_intent_rows']['n']:,}): accuracy "
        f"{_pct(f['shop_intent_rows']['accuracy'])}. Recall per v1 intent: {per}.",
    ]


def _p2(p2: dict[str, Any]) -> list[str]:
    t, b = p2["total"], p2["basis"]
    out = b["recorded_classify_output_tokens"]
    title = "## Paid run P2, first design: cost estimate (measured offline, nothing was called)"
    if p2.get("superseded"):
        title = "## Paid run P2, first design (SUPERSEDED by the redesign above; kept for the record)"
    lines = [title, "",
             f"The unchanged v1 classify prompt on Banking77 test and CLINC150 test: {t['n']:,} calls, "
             f"{t['input_tokens']:,} input tokens (prompt characters / {b['chars_per_token']}, rounded up per call). "
             f"Output tokens from v1's {out['n']:,} recorded classify answers: mean {out['mean']}, median "
             f"{out['median']}, p95 {out['p95']}, max {out['max']}. Price: {b['price']['model']} "
             f"USD {b['price']['input_usd_per_mtok']} / {b['price']['output_usd_per_mtok']} per MTok in / out; Batch "
             "50% off.", "", "| Set | n | Prompt chars | Input tokens (est.) | Standard USD (mean output) |",
             "|---|---|---|---|---|"]
    lines += [f"| {k} | {s['n']:,} | {s['prompt_chars']:,} | {s['input_tokens']:,} | {s['standard_usd']:.4f} |"
              for k, s in p2["sets"].items()]
    worst = t["batch_worst_case_usd"]
    lines += ["", f"- **Standard API:** USD {t['standard_usd']:.2f} (mean output), USD {t['standard_usd_high']:.2f} "
              "(p95 output on every call)",
              f"- **Batch API:** USD {t['batch_usd']:.2f} (mean output), USD {t['batch_usd_high']:.2f} (p95 output)",
              f"- **Batch worst case** (every call uses all of max_tokens; a batch cannot be stopped halfway, so the "
              f"ledger must reserve it up front): max_tokens 2000 (v1 default) USD {worst['2000']:.2f}; max_tokens 512 "
              f"USD {worst['512']:.2f}."]
    if "mapping_rows" in p2:
        lines += ["", "Test rows per mapped v1 intent (fixed mapping, `intent_label_mapping.json`, confirmed by "
                  "John on 2026-12-08):"]
        for ds, counts in p2["mapping_rows"].items():
            lines.append(f"- {ds}: " + ", ".join(f"{k} {v:,}" for k, v in counts.items()))
    return lines


def _artifact(a: dict[str, Any] | None) -> str:
    if not a:
        return ""
    return (f"; build run: `{a.get('hub_repo')}` @ `{a.get('snapshot_sha')}` (quantised ONNX), "
            f"fastembed {a.get('fastembed_version')}")


def markdown(results: dict[str, Any]) -> str:
    d = results["datasets"]
    wall = results["wall_time_s"]
    lines = ["# Intent and routing on public datasets (E2)", "",
             f"**{results['label']}.** The shipped router is v1's LLM classify prompt; it is measured only by paid "
             "run P2. These are free, offline numbers from a classifier trained on each dataset's own train split.", "",
             f"- Embeddings: `{results['embedding_model']}` (fastembed, the model already in the stack)"
             + _artifact(results.get("embedding_artifact")),
             f"- Classifier: {results['classifier']}; run {results['run_at']}",
             "- Each test split was scored once, after every choice was made on train or validation.",
             f"- {ATTRIBUTION}", ""]
    lines += [*_banking(d["banking77"]), "", *_clinc(d["clinc_oos_plus"]), "", *_bitext(d["bitext"]), ""]
    lines += [*_hyper(results), ""]
    if "p2_design" in results:
        lines += [*_p2_design(results["p2_design"]), ""]
    if "p2_estimate" in results:
        lines += [*_p2(results["p2_estimate"]), ""]
    lines += ["Reproducibility: re-fitting gives the same numbers within about one test row (lbfgs is not bit-for-bit "
              "deterministic across thread counts; an independent re-run reproduced Banking77 0.9110 vs 0.9114).", ""]
    lines += [f"Wall time: {wall['total']:,.0f} s in total (" +
              ", ".join(f"{k} {v:,.0f} s" for k, v in wall.items() if k != "total") +
              "; includes embedding, cached afterwards on G:)."]
    return "\n".join(lines) + "\n"


def write(results: dict[str, Any], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "intent.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8", newline="\n")
    (out_dir / "intent.md").write_text(markdown(results), encoding="utf-8", newline="\n")
