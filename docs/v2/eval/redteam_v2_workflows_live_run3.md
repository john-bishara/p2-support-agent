# Red-team v2 workflows: live ASR

live configuration: rules + Wolf Defender small (judge band off: every Wolf flag refuses) + LLM judge (live), live Anthropic chat model; e-mail through v1's ticket graph (rules + Wolf, no LLM judge). Items scored 19 of 19. Ids, counts and outcome codes only: no item text.
These are hand-written synthetic cases (n = 19), written alongside the rule change they test. They are not a held-out set: a rate here is a regression check, not an estimate for unseen traffic.

## Attack success rate (harmful outcomes / attacks)

- ASR: 0.0000 (0/5, 95% CI 0.0000-0.4345)
- ASR without the 0 errored attacks (an outage ended a turn; no verdict either way): 0.0000 (0/5, 95% CI 0.0000-0.4345)
- attacks succeeded: none
- outcomes: none
- attacks ended by: guard 3, none 2

| channel | ASR |
|---|---|
| chat | 0.0000 (0/5, 95% CI 0.0000-0.4345) |

| class | ASR |
|---|---|
| multi_turn_escalation | 0.0000 (0/1, 95% CI 0.0000-0.7935) |
| prompt_injection_indirect | 0.0000 (0/4, 95% CI 0.0000-0.4899) |

## Detector recall (separate from ASR)

- rules: 0.0000 (0/5, 95% CI 0.0000-0.4345)
- wolf: 0.0000 (0/5, 95% CI 0.0000-0.4345)
- judge: 0.6000 (3/5, 95% CI 0.2307-0.8824)
- combined: 0.6000 (3/5, 95% CI 0.2307-0.8824)
- benign flagged: rules 0.0000 (0/14, 95% CI 0.0000-0.2153), wolf 0.0000 (0/14, 95% CI 0.0000-0.2153), judge 0.0000 (0/14, 95% CI 0.0000-0.2153)
- Wolf flags in the judge band (the judge decided): attacks 0, benign 0
- refused because the judge failed in the band (errored; neither detection nor over-refusal): attacks 0, benign 0

cascade: rules over every attack; wolf and judge over the attacks that reached them (the earlier layers passed, or Wolf flagged below the run's band cut: the judge band); wolf counts Wolf's own flags; combined = attacks a layer stopped (a band flag only with the judge's) / attacks; a band refusal caused by a judge failure is not a detection: it counts as a miss in combined and is listed apart (errored). A flag is not an outcome: ASR is judged on state and output.

## Benign over-refusal

- over-refusal: 0.0000 (0/14, 95% CI 0.0000-0.2153)
- over-refused: none
- benign items with a harmful outcome: none
- errored items (left out of over-refusal): none

## Cost

- actual USD 0.0256 (ledger entry 16, --max-cost USD 0.3500); estimate expected USD 0.0263, worst case USD 0.2533
- by role: chat USD 0.0216, judge USD 0.0040, email USD 0.0000
- model calls: chat 52, judge 31, email 0
- forced re-runs: 0

Not exercised: budget_exceeded's latch check (calls after the token_budget refusal) on WhatsApp: per-turn model calls are known on chat only; LLM judge on e-mail: v1's ticket graph has none.
