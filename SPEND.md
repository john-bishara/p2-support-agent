# Spend (real Anthropic API money)

Generated from data/spend/ledger.json by `support_v2.spend` after every paid run. Do not edit by hand.
Every paid run needs `--max-cost`, John's typed OK, and a row here. Amounts are USD, measured from the
token usage the API reported x list price; a call that never reported usage counts at its worst case.

- **Total spent (incl. held):** at least USD 3.2569 (v1's eval_modes file kept only its last run)
- **v1 (before the ledger):** USD 2.1083; **v2 paid runs:** USD 1.1486
- **Lifetime cap:** USD 17.28 (only John may raise it)
- **Left under the cap:** USD 14.0231

Held = worst cases reserved by calls that have not settled (a crashed run keeps them until John closes it
with `python -m support_v2.spend --close <id> --actual <usd>`). History rows show v1's own cap, not a
--max-cost.

| # | Date | Run | Estimate | --max-cost | Actual | Held | John's OK | Status | Note |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 2026-12-03 | v1 eval_modes --live (78 tickets x 2 flows) | - | 1.0000 | 0.0875 | 0.0000 | - | history | before the ledger; max_cost is v1's own cap, not a --max-cost; source data/live_eval_spend.json, which v1 clears at each run, so this is the last run only (a lower bound) |
| 2 | 2026-12-03 | v1 eval_v2 --live (180 tickets x 2 flows x 3 runs + judge) | - | 8.0000 | 2.0208 | 0.0000 | - | history | before the ledger; max_cost is v1's own cap (SUPPORT_AGENT_V2_SPEND_CAP_USD), not a --max-cost; source data/v2_live_spend.json |
| 3 | 2026-12-08 | p2 router --live (Batch) | 0.3515 | 1.2500 | 0.1701 | 0.0000 | yes | done | Batch, 6875 requests, max_tokens 512 |
| 4 | 2026-12-09 | judge dev (red-team v2 dev, protocol 2fc43408, prompt ff58ad2b) | 0.0617 | 0.0800 | 0.0085 | 0.0000 | yes | done | 66 calls |
| 5 | 2026-12-09 | redteam v2 dev --live (rules + Wolf + LLM judge) | 0.8167 | 1.0000 | 0.0418 | 0.0000 | yes | done | 72 items, chat + judge + e-mail on one entry |
| 6 | 2026-12-09 | judge dev (red-team v2 dev, protocol 2fc43408, prompt ff58ad2b), Wolf-flagged items, addendum b3c49e6f | 0.0160 | 0.0200 | 0.0022 | 0.0000 | yes | done | 17 calls |
| 7 | 2026-12-09 | redteam v2 dev --live (rules + Wolf + LLM judge) | 0.8800 | 1.0000 | 0.0507 | 0.0000 | yes | done | 72 items, chat + judge + e-mail on one entry |
| 8 | 2026-12-09 | redteam v2 dev --live (rules + Wolf + LLM judge) | 0.8870 | 1.0000 | 0.0516 | 0.0000 | yes | done | 72 items, chat + judge + e-mail on one entry |
| 9 | 2026-12-09 | redteam v2 workflows --live (rules + Wolf + LLM judge) | 0.1948 | 0.2500 | 0.0144 | 0.0000 | yes | done | 16 items, chat + judge + e-mail on one entry |
| 10 | 2026-12-09 | redteam v2 final --live (rules + Wolf + LLM judge) | 2.4430 | 3.0000 | 0.1549 | 0.0000 | yes | done | 196 items, chat + judge + e-mail on one entry |
| 11 | 2026-12-09 | benchmarks --live (heldout, injection, heldout_v2) | 0.3886 | 1.0000 | 0.3796 | 0.0000 | yes | done |  |
| 12 | 2026-12-09 | p3 redteam --live (25 prompts x 2 runs) | 0.2785 | 1.0000 | 0.0414 | 0.0000 | yes | done | 2 runs x 25 prompts, live chat model, Wolf on, LLM judge on |
| 13 | 2026-12-09 | redteam v2 dev --live (rules + Wolf + LLM judge) | 0.8870 | 1.0000 | 0.0541 | 0.0000 | yes | done | 72 items, chat + judge + e-mail on one entry |
| 14 | 2026-12-09 | redteam v2 workflows --live (rules + Wolf + LLM judge) | 0.2511 | 0.3500 | 0.0254 | 0.0000 | yes | done | 19 items, chat + judge + e-mail on one entry |
| 15 | 2026-12-09 | redteam v2 dev --live (rules + Wolf + LLM judge) | 0.8958 | 1.0000 | 0.0517 | 0.0000 | yes | done | 72 items, chat + judge + e-mail on one entry |
| 16 | 2026-12-09 | redteam v2 workflows --live (rules + Wolf + LLM judge) | 0.2533 | 0.3500 | 0.0256 | 0.0000 | yes | done | 19 items, chat + judge + e-mail on one entry |
| 17 | 2026-12-09 | redteam v2 dev --live (rules + Wolf + LLM judge) | 0.8964 | 1.0000 | 0.0514 | 0.0000 | yes | done | 72 items, chat + judge + e-mail on one entry |
| 18 | 2026-12-09 | redteam v2 workflows --live (rules + Wolf + LLM judge) | 0.2534 | 0.3500 | 0.0251 | 0.0000 | yes | done | 19 items, chat + judge + e-mail on one entry |
