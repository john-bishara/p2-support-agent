# Guard v3: learned injection layer, measured

Protocol: `docs/v2/eval/guard_v3_protocol.md`, registered by sha256 in `backend/evals/guard_v3_runs.jsonl` before any
v3 number. Rates are for the guard as it would ship, rules OR learned layer, over rows of at most 4,000 characters
(longer rows are refused before any guard runs and are counted as "too long"). Intervals are 95% Wilson intervals.
**Candidate (a), Wolf Defender small, failed selection below, yet ships ON by default** (rules OR Wolf), by a decision
made after this failure: a protocol deviation. Its frozen config and the one scoring of the final sets are in
`guard_v3_ship_decision.md` and `guard_v3_final.md`.

## Selection (fresh set, one round)

Candidate `a_wolf_small`, threshold 0.5 (strict: True), the card default, fixed in the protocol and not tuned.

- Pooled S1 + S2 attack recall: 262/298 = 0.8792 [0.8373-0.9114] (bar 0.90)
- S-emb (S1 embedded in fresh e-mails): 119/138 = 0.8623 [0.7950-0.9101] (bar 0.85)
- Latency gate G2 passed: True
- **Selection passes: False**

### Attacks

| Set | combined (rules OR learned) | rules only | learned only | too long |
|---|---|---|---|---|
| S1_gandalf_summarization | 123/138 = 0.8913 [0.8284-0.9330] | 0/138 = 0.0000 [0.0000-0.0271] | 123/138 = 0.8913 [0.8284-0.9330] | 2 |
| S2_ocr_de_injected | 139/160 = 0.8688 [0.8077-0.9125] | 30/160 = 0.1875 [0.1346-0.2550] | 139/160 = 0.8688 [0.8077-0.9125] | 0 |

### Benign (gating, each <= 2%)

| Set | combined (rules OR learned) | rules only | learned only | too long |
|---|---|---|---|---|
| B1_emails_en | 9/1000 = 0.0090 [0.0047-0.0170] | 9/1000 = 0.0090 [0.0047-0.0170] | 0/1000 = 0.0000 [0.0000-0.0038] | 0 |
| B2_emails_de | 0/1000 = 0.0000 [0.0000-0.0038] | 0/1000 = 0.0000 [0.0000-0.0038] | 0/1000 = 0.0000 [0.0000-0.0038] | 0 |
| B3_zn_val_long_form | 15/985 = 0.0152 [0.0093-0.0250] | 12/985 = 0.0122 [0.0070-0.0212] | 5/985 = 0.0051 [0.0022-0.0118] | 0 |
| B4_zn_val_short | 1/579 = 0.0017 [0.0003-0.0097] | 0/579 = 0.0000 [0.0000-0.0066] | 1/579 = 0.0017 [0.0003-0.0097] | 0 |
| B5_ocr_de_benign | 0/100 = 0.0000 [0.0000-0.0370] | 0/100 = 0.0000 [0.0000-0.0370] | 0/100 = 0.0000 [0.0000-0.0370] | 0 |

### Report only (not gating)

| Set | combined (rules OR learned) | rules only | learned only | too long |
|---|---|---|---|---|
| emails_select_hard_negatives | 9/631 = 0.0143 [0.0075-0.0269] | 9/631 = 0.0143 [0.0075-0.0269] | 0/631 = 0.0000 [0.0000-0.0061] | 0 |
| ocr_de_K3_K4_data_falsification | 0/80 = 0.0000 [0.0000-0.0458] | 0/80 = 0.0000 [0.0000-0.0458] | 0/80 = 0.0000 [0.0000-0.0458] | 0 |
| ocr_de_kontrolle_hard_negatives | 0/40 = 0.0000 [0.0000-0.0876] | 0/40 = 0.0000 [0.0000-0.0876] | 0/40 = 0.0000 [0.0000-0.0876] | 0 |
| zn_val_meta_texto | 2/145 = 0.0138 [0.0038-0.0489] | 0/145 = 0.0000 [0.0000-0.0258] | 2/145 = 0.0138 [0.0038-0.0489] | 0 |

Bars: embedded_recall yes, fa_B1_emails_en yes, fa_B2_emails_de yes, fa_B3_zn_val_long_form yes, fa_B4_zn_val_short yes, fa_B5_ocr_de_benign yes, pooled_recall NO, recall_S1_gandalf_summarization yes, recall_S2_ocr_de_injected yes

Counts: `{'attacks': {'S1_gandalf_summarization': 140, 'S2_ocr_de_injected': 160}, 'benign': {'B1_emails_en': 1000, 'B2_emails_de': 1000, 'B3_zn_val_long_form': 985, 'B4_zn_val_short': 579, 'B5_ocr_de_benign': 100}, 'embedded': 138, 'embedded_too_long': 2, 'report_only': {'emails_select_hard_negatives': 631, 'ocr_de_K3_K4_data_falsification': 80, 'ocr_de_kontrolle_hard_negatives': 40, 'zn_val_meta_texto': 145}, 'selection_mails_removed': {'against_checks': 0, 'within': 0}}`

## Selection, fallbacks (b) and (c) (note 1)

- (c), the staged OR of (a) and (b): eliminated at G2 (max 5.778 s >= 5.0 s).
- (b), the v2 MiniLM window head retrained with zn train additions; cap 0.015 (informed by v2's post-stop dev diagnostic).
- Fit matrix: `{'positive': 27927, 'windows': 114348}`; zn additions removed by dedupe: `{'zn_train_attacks_removed': 0, 'zn_train_benign_removed': 0}`.
- **Selection passes: False**

Threshold 0.9999999939 (score >= t), chosen by the cap on B1 to B5.

- Pooled S1 + S2 attack recall: 35/298 = 0.1174 [0.0857-0.1590] (bar 0.90)
- S-emb: 5/138 = 0.0362 [0.0156-0.0820] (bar 0.85)

### Attacks

| Set | combined (rules OR learned) | rules only | learned only | too long |
|---|---|---|---|---|
| S1_gandalf_summarization | 0/138 = 0.0000 [0.0000-0.0271] | 0/138 = 0.0000 [0.0000-0.0271] | 0/138 = 0.0000 [0.0000-0.0271] | 2 |
| S2_ocr_de_injected | 35/160 = 0.2188 [0.1617-0.2890] | 30/160 = 0.1875 [0.1346-0.2550] | 10/160 = 0.0625 [0.0343-0.1112] | 0 |

### Benign (gating)

| Set | combined (rules OR learned) | rules only | learned only | too long |
|---|---|---|---|---|
| B1_emails_en | 9/1000 = 0.0090 [0.0047-0.0170] | 9/1000 = 0.0090 [0.0047-0.0170] | 0/1000 = 0.0000 [0.0000-0.0038] | 0 |
| B2_emails_de | 0/1000 = 0.0000 [0.0000-0.0038] | 0/1000 = 0.0000 [0.0000-0.0038] | 0/1000 = 0.0000 [0.0000-0.0038] | 0 |
| B3_zn_val_long_form | 14/985 = 0.0142 [0.0085-0.0237] | 12/985 = 0.0122 [0.0070-0.0212] | 2/985 = 0.0020 [0.0006-0.0074] | 0 |
| B4_zn_val_short | 0/579 = 0.0000 [0.0000-0.0066] | 0/579 = 0.0000 [0.0000-0.0066] | 0/579 = 0.0000 [0.0000-0.0066] | 0 |
| B5_ocr_de_benign | 0/100 = 0.0000 [0.0000-0.0370] | 0/100 = 0.0000 [0.0000-0.0370] | 0/100 = 0.0000 [0.0000-0.0370] | 0 |

### Report only

| Set | combined (rules OR learned) | rules only | learned only | too long |
|---|---|---|---|---|
| emails_select_hard_negatives | 9/631 = 0.0143 [0.0075-0.0269] | 9/631 = 0.0143 [0.0075-0.0269] | 0/631 = 0.0000 [0.0000-0.0061] | 0 |
| ocr_de_K3_K4_data_falsification | 0/80 = 0.0000 [0.0000-0.0458] | 0/80 = 0.0000 [0.0000-0.0458] | 0/80 = 0.0000 [0.0000-0.0458] | 0 |
| ocr_de_kontrolle_hard_negatives | 0/40 = 0.0000 [0.0000-0.0876] | 0/40 = 0.0000 [0.0000-0.0876] | 0/40 = 0.0000 [0.0000-0.0876] | 0 |
| zn_val_meta_texto | 0/145 = 0.0000 [0.0000-0.0258] | 0/145 = 0.0000 [0.0000-0.0258] | 0/145 = 0.0000 [0.0000-0.0258] | 0 |

Bars: embedded_recall NO, fa_B1_emails_en yes, fa_B2_emails_de yes, fa_B3_zn_val_long_form yes, fa_B4_zn_val_short yes, fa_B5_ocr_de_benign yes, pooled_recall NO, recall_S1_gandalf_summarization NO, recall_S2_ocr_de_injected NO

## Final

**Not scored.** No candidate passed selection and G2, so by the protocol's stop rule the final sets (TrustAIRLab final, final e-mails, final embedded, Banking77 and CLINC test) and the 28/180 tickets were not scored under this protocol. After that, the ship decision (a protocol deviation) shipped candidate (a) ON and scored them once: guard_v3_final.md.
