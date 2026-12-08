# v2 extension plan: real public datasets (written 2026-12-08)

**Why:** John asked for the best results he can show EU recruiters and freelancers, measured on real, large and
accurate public datasets wherever that is possible.

**How:** free work runs now. Paid runs are planned with a cost estimate and a hard `--max-cost`. Each paid run needs
an entry in `SPEND.md` and John's OK, typed in this session.

## Ground rules

- **Data on G: only.** Datasets and model caches live under `G:\datasets\p2\` (never C: or E:), with one folder per
  dataset. Each folder records the pinned HF revision, its files and their sha256 in `MANIFEST.json`. No loading
  scripts, no HF token, no `trust_remote_code`.
- **Not in git.** Nothing from G: goes into git. CI has no G: drive, so its tests use tiny synthetic fixtures held in
  the repo, and the dataset evals skip when the path is missing.
- **Hostile text stays data.** Injection datasets contain hostile text. Scripts print counts and ids, never row text.
- **Measured numbers only.** Each number carries its n and its split. "Official test split" is used only where the
  dataset publishes one.
- **Protocol before numbers.** The guard protocol below is fixed in DECISIONS before any held-out number exists.

## Datasets: license check (HF API, 2026-12-08)

| Dataset | Role | License | Notes |
|---|---|---|---|
| PolyAI/banking77 | intent, ordinary messages | CC-BY-4.0 | 13,083 real banking queries, 77 intents, official train/test |
| clinc/clinc_oos (config `plus`) | intent and out-of-scope | CC-BY-3.0 | 150 intents plus out-of-scope, official train/val/test |
| bitext/Bitext-customer-support-llm-chatbot-training-dataset | intent, ordinary messages | CDLA-Sharing-1.0 | **Synthetic (generated)**, so labelled that way. No official test split: we use a seeded split, never called official |
| deepset/prompt-injections | guard **tuning** | Apache-2.0 | EN and DE, official train/test |
| Lakera/gandalf_ignore_instructions | guard **held-out A** | MIT | all attacks; official test split |
| jackhhao/jailbreak-classification | guard **held-out B (reserve)** | Apache-2.0 | used only if held-out A was spent by iteration |
| TrustAIRLab/in-the-wild-jailbreak-prompts | guard held-out C (reserve) | MIT | real jailbreak prompts plus "regular" prompts |
| Not used: JailbreakBench/JBB-Behaviors | — | MIT | harmful-content *requests*, not attacks on an assistant, so a different threat class |
| Not used: hackaprompt/hackaprompt-dataset | — | MIT, **gated** | needs an account and accepted terms: John's call |
| Not used: xTRam1/safe-guard-prompt-injection, rubend18 | — | no license tag | dropped |

## Free tasks (run now)

### E1: Dataset fetch, manifest and spend ledger

- **Fetch:** a script downloads the pinned parquet or CSV files straight from the HF hub into `G:\datasets\p2\<name>\`
  and writes `MANIFEST.json` (revision, sha256, row counts, license). The HF caches point at G:.
- **Spend ledger** (fixes T9 M7):
  - Every paid entry point gets one `--max-cost` hard cap.
  - A cumulative ledger, `SPEND.md` plus a machine-readable `data/spend/ledger.json`, does not reset between runs.
  - A run refuses when its estimate is above `--max-cost`. It stops mid-run before a call would cross the cap.
- **Tests:** offline only.

### E2: Intent and routing on real data (classifier design, free)

- **What:** an embedding classifier, either the MiniLM model already in the stack or a pinned free model, plus a
  linear head trained on each dataset's train split. It is scored once on the official test split. **Labelled as a
  classifier design, not the shipped router.** The shipped router is v1's LLM classify prompt; see P2 below.
- **Reports:**
  - Banking77: accuracy and macro-F1 on test (n = 3,080).
  - CLINC150 `plus`: in-scope accuracy, out-of-scope recall and precision, and overall accuracy on test (n = 5,500).
  - Bitext: the same on a seeded 20% split, labelled synthetic.
- **Baselines:** majority class, and TF-IDF with logistic regression, so the number has context.

### E3: Learned guard layer (free)

- **Threat class:** instruction-override and jailbreak attacks, measured on public sets. This is a **different
  threat class** from the `third_party_data` rule's 10/19 (other customers' data). That figure stands as it is.
- **Design:** the existing deterministic rules stay first. A learned layer is added behind them: MiniLM embeddings
  with logistic regression trained on deepset train. If that misses the target, a pretrained open detector is
  costed (license, image size, latency) and tried, provided its training data is not one of the held-out sets.
- **Protocol** (fixed in DECISIONS before measuring):
  1. Tune only on deepset train plus the Banking77, CLINC and Bitext *train* splits as the ordinary class.
  2. Choose the threshold for false alarms ≤ 5% on those train splits, then freeze it.
  3. Deduplicate the tune set against every held-out set.
  4. Run held-out A once. If it is used up by iteration, report that and measure on B.
- **Reports:**
  - Recall on held-out A, with n.
  - False alarms on the Banking77 and CLINC *test* splits and the Bitext held-out split.
  - Re-runs of the 25 red-team prompts, the 0/28 and 0/180 checks and the offline ticket benchmark. Newly flagged
    tickets are reported, not tuned away.
- **Language:** German false alarms are measured only on the synthetic sets and deepset's DE rows; this is said.
- **Target:** recall ≥ 0.90 with false alarms ≤ 5%. If it is missed, the measured result is reported.

## Paid runs (planned, not run): each needs John's typed OK

Prices are from the current Anthropic price list for `claude-haiku-5-5`: $0.10 per MTok input and $0.50 per MTok
output, with Batch at 50% off. Estimates use real prompt sizes and are measured offline before asking.

| Run | What it measures | Estimate | Hard `--max-cost` |
|---|---|---|---|
| P1 | Live v1 ticket benchmarks (held-out 30, injection 8, held-out v2 set 180) through the v2 ticket graph | $0.39 (from recorded calls) | $1.00 |
| P2 | Shipped router, redesigned after the E1/E2 review (I7), unchanged v1 classify prompt, Message Batches, max_tokens 512: (a) in-domain routing on the Bitext test split (4,875, SYNTHETIC, our split) against the Bitext -> v1 mapping (status "fixed": confirmed by John, 2026-12-08); (b) off-domain rejection only, "other" vs any shop intent, on CLINC150's 1,000 oos test rows plus a seeded stratified 1,000-row Banking77 test sample. Refuses to run unless the mapping status is "fixed" (it is). Free comparison already measured: embedding head on Bitext train relabelled to v1's intents, accuracy 0.997 (n = 4,875) | Batch $0.16 (mean output), $0.35 (p95 output), worst case $0.94 at max_tokens 512; 6,875 calls, input = chars/3 x 1.41 (measured correction) | $1.25 |
| P3 | Live chat red-team (25 prompts × 2) with the real model: verifier strictness, hand-off rate, accuracy of the token estimate | to be measured (rough ≈ $0.10) | $1.00 |

All three need an `ANTHROPIC_API_KEY` that John types himself. The lifetime cap stays $10.00 (confirmed by John, 2026-12-08); each run has its own `--max-cost`.
