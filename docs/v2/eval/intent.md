# Intent and routing on public datasets (E2)

**classifier design trained per dataset, not the shipped LLM router.** The shipped router is v1's LLM classify prompt; it is measured only by paid run P2. These are free, offline numbers from a classifier trained on each dataset's own train split.

- Embeddings: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (fastembed, the model already in the stack); build run: `Qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q` @ `faf4aa4225822f3bc6376869cb1164e8e3feedd0` (quantised ONNX), fastembed 0.9.1
- Classifier: scikit-learn 1.9.1 LogisticRegression (lbfgs); TF-IDF word 1-2 grams; run 2026-12-08T05:58:29+00:00
- Each test split was scored once, after every choice was made on train or validation.
- Data: Banking77 (PolyAI, CC-BY-4.0), CLINC150 (clinc, CC-BY-3.0), Bitext customer-support dataset (Bitext, CDLA-Sharing-1.0), downloaded unchanged from the Hugging Face hub at the revisions below.

## Banking77: official test split, n = 3,080 (train n = 10,003)

Source: `PolyAI/banking77` @ `1846984189f2bc0ac51c6fc3a600fa9e1714e0c6` (cc-by-4.0)

| Classifier | n | Accuracy | Macro-F1 |
|---|---|---|---|
| majority class | 3,080 | 1.3% | 0.0% |
| TF-IDF + logistic regression | 3,080 | 89.2% | 89.3% |
| MiniLM embeddings + logistic regression | 3,080 | 91.1% | 91.1% |

## CLINC150 `plus`: official test split, n = 5,500 (train n = 15,250, validation n = 3,100)

Source: `clinc/clinc_oos` @ `155b9c710419136e17307b80d0a13e68cd46b4ec` (cc-by-3.0)

Out-of-scope handling for the embedding model, chosen on validation only: **in-scope model + threshold 0.85** (criterion: mean of in-scope accuracy and oos recall on the validation split; dedicated class 0.829, best threshold 0.85 -> 0.8854). Baselines: dedicated class.

| Classifier | n | In-scope accuracy | In-scope rejected as oos | OOS recall | OOS precision | Overall accuracy |
|---|---|---|---|---|---|---|
| majority class | 5,500 (in-scope 4,500, oos 1,000) | 0.0% | 100.0% | 100.0% | 18.2% | 18.2% |
| TF-IDF + logistic regression | 5,500 (in-scope 4,500, oos 1,000) | 90.6% | 0.8% | 34.6% | 90.1% | 80.4% |
| MiniLM embeddings + logistic regression | 5,500 (in-scope 4,500, oos 1,000) | 86.6% | 12.4% | 81.9% | 59.6% | 85.8% |

In-scope rejected as oos = in-scope requests the classifier turned away (the price of the recall-weighted threshold criterion fixed before scoring).

## Bitext (SYNTHETIC data; synthetic, our split: exact duplicates dropped, then seed 42, 80/20 stratified by intent): test n = 4,875

Source: `bitext/Bitext-customer-support-llm-chatbot-training-dataset` @ `430d1a89bd93bd1fa23c16f29dd53e73f0087443` (cdla-sharing-1.0). 26,872 rows, 2,501 exact duplicates dropped before the split; train n = 19,496. 27 intents in 11 categories; category routing = the category of the predicted intent. Not an official split, and the texts are generated from templates, so these scores are optimistic.

| Classifier | n | Intent accuracy | Macro-F1 | Category routing accuracy |
|---|---|---|---|---|
| majority class | 4,875 | 4.1% | 0.3% | 8.2% |
| TF-IDF + logistic regression | 4,875 | 99.2% | 99.1% | 99.8% |
| MiniLM embeddings + logistic regression | 4,875 | 99.7% | 99.7% | 99.9% |

## Hyperparameters (chosen on a 10% hold-out of each train split)

- banking77: tfidf_logreg C=100, embedding_logreg C=100
- clinc_oos_plus: tfidf_logreg C=100, embedding_logreg C=10, embedding_logreg_inscope_only C=100
- bitext: tfidf_logreg C=10, embedding_logreg C=100

## Paid run P2, redesigned (review I7): plan and estimate; nothing was called

- **(a) In-domain routing:** the unchanged v1 classify prompt on the Bitext test split (n = 4,875, SYNTHETIC, our split), scored against the Bitext -> v1 intent mapping (in-domain mappings status "fixed", confirmed by John on 2026-12-08, in `intent_label_mapping.json`).
- **(b) Off-domain rejection only:** CLINC150 test oos rows (n = 1,000) plus a seeded (42), stratified Banking77 test sample (n = 1,000, from the 73 labels mapped 'default other'), scored only as 'other' vs 'any shop intent'.
- **Cost** (6,875 calls, 1,152,728 input tokens = prompt characters / 3 x 1.41, the worst real/estimate ratio measured on recorded v1 calls; output from v1's recorded classify answers, mean 57.2, p95 171): standard USD 0.31 (p95 output USD 0.70); **Batch USD 0.16** (p95 USD 0.35). Batch worst case at max_tokens 512: USD 0.94. **`--max-cost` USD 1.25** (max(Batch worst case at max_tokens 512, standard p95) x 1.2, rounded up to USD 0.25; a Batch must fit whole under --max-cost).

**Free comparison for (a), computed now:** MiniLM + LR trained on Bitext train relabelled to v1's 7 intents (fixed mapping, confirmed by John 2026-12-08), scored once on the Bitext test split (SYNTHETIC, our split). n = 4,875: accuracy 99.7%, macro-F1 99.6% (C = 10); rows whose v1 intent is a shop intent (n = 1,852): accuracy 99.6%. Recall per v1 intent: complaint 99.0% (n = 200), order_status 99.2% (n = 617), other 99.8% (n = 3,023), product_question 100.0% (n = 330), return_refund 99.9% (n = 705).

## Paid run P2, first design (SUPERSEDED by the redesign above; kept for the record)

The unchanged v1 classify prompt on Banking77 test and CLINC150 test: 8,580 calls, 1,013,067 input tokens (prompt characters / 3, rounded up per call). Output tokens from v1's 1,236 recorded classify answers: mean 57.2, median 18, p95 171, max 336. Price: claude-haiku-5-5 USD 0.1 / 0.5 per MTok in / out; Batch 50% off.

| Set | n | Prompt chars | Input tokens (est.) | Standard USD (mean output) |
|---|---|---|---|---|
| banking77_test | 3,080 | 1,115,676 | 372,932 | 0.1254 |
| clinc_oos_plus_test | 5,500 | 1,914,956 | 640,135 | 0.2213 |

- **Standard API:** USD 0.35 (mean output), USD 0.83 (p95 output on every call)
- **Batch API:** USD 0.17 (mean output), USD 0.42 (p95 output)
- **Batch worst case** (every call uses all of max_tokens; a batch cannot be stopped halfway, so the ledger must reserve it up front): max_tokens 2000 (v1 default) USD 4.34; max_tokens 512 USD 1.15.

Test rows per mapped v1 intent (fixed mapping, `intent_label_mapping.json`, confirmed by John on 2026-12-08):
- banking77: other 2,920, return_refund 80, delivery_issue 40, order_status 40
- clinc_oos_plus: other 5,470, order_status 30

Reproducibility: re-fitting gives the same numbers within about one test row (lbfgs is not bit-for-bit deterministic across thread counts; an independent re-run reproduced Banking77 0.9110 vs 0.9114).

Wall time: 838 s in total (banking77 335 s, clinc_oos_plus 272 s, bitext 230 s; includes embedding, cached afterwards on G:).
