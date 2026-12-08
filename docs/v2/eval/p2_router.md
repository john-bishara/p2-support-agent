# P2: shipped router, Bitext (SYNTHETIC) in-domain + real off-domain sets (live, Message Batches)

Model `claude-haiku-5-5`, max_tokens 512, v1 classify prompt unchanged. Batch `msgbatch_011GpNFyp74mTecNZ1X1yJwU`, ledger entry 3. Intervals are 95% Wilson.

**Bitext is SYNTHETIC (generated) customer-support text and our own seeded split (duplicates dropped, seed 42, 80/20 stratified by intent); it is not an official test split.**

Cost: estimate USD 0.3515, reserved USD 1.0023, actual USD 0.1701 (Batch price, from the API's usage; 930567 input / 494442 output tokens).

## (a) In-domain routing: Bitext test split (SYNTHETIC)

n scored 4875 of 4875 (0 invalid answers counted wrong, 0 not scored). Scored against the fixed mapping.

- accuracy (all rows; 'other' is the largest class): 0.7883 (95% CI 0.7766-0.7995, 3843/4875)
- accuracy on shop-intent rows only (true intent not 'other'): 0.6539 (95% CI 0.6319-0.6752, 1211/1852)
- macro-F1: 0.7125 (macro-F1 is over the 5 v1 intents present in the true labels; predictions of absent intents or 'invalid' only lower recall)

| v1 intent | n | recall (95% CI) | predicted |
|---|---|---|---|
| complaint | 200 | 1.0000 (95% CI 0.9812-1.0000, 200/200) | 338 |
| order_status | 617 | 0.5689 (95% CI 0.5295-0.6074, 351/617) | 379 |
| other | 3023 | 0.8707 (95% CI 0.8582-0.8822, 2632/3023) | 3087 |
| product_question | 330 | 0.3818 (95% CI 0.3310-0.4353, 126/330) | 221 |
| return_refund | 705 | 0.7574 (95% CI 0.7245-0.7876, 534/705) | 638 |

Confusion counts (true intent -> predicted: count):

- complaint: complaint 200
- order_status: delivery_issue 11, order_status 351, other 152, product_question 1, return_refund 102
- other: complaint 95, delivery_issue 176, order_status 28, other 2632, product_question 92
- product_question: b2b_quote_request 7, delivery_issue 18, other 177, product_question 126, return_refund 2
- return_refund: complaint 43, other 126, product_question 2, return_refund 534

## (b) Off-domain rejection (correct answer: 'other')

| set | n scored | said other (95% CI) | false shop intent | invalid |
|---|---|---|---|---|
| CLINC150 oos test | 1000 / 1000 | 0.8600 (95% CI 0.8371-0.8801, 860/1000) | 140 | 0 |
| Banking77 test, stratified sample | 1000 / 1000 | 0.7610 (95% CI 0.7336-0.7864, 761/1000) | 239 | 0 |
| both | 2000 / 2000 | 0.8105 (95% CI 0.7927-0.8271, 1621/2000) | 379 | 0 |

clinc_oos predicted-label counts: delivery_issue 1, order_status 3, other 860, product_question 131, return_refund 5

banking77 predicted-label counts: complaint 101, delivery_issue 2, order_status 26, other 761, product_question 76, return_refund 34
