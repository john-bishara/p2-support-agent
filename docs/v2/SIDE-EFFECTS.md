# v2 side-effecting paths (audit, 2026-12-08)

Every path in `backend/src/support_v2` that changes state outside the turn itself: who can trigger it, what
authorises it, whether a human must approve it, what it audits, and the test that pins it. Evaluation-only code
(`benchmarks/`, `guard_eval/`, `intent_eval/`, `datasets/`) writes only report files and is not reachable from the api.

The rule from the hardening brief: a successful prompt injection may change what the model *asks for*; it must never
change *who* a tool acts for, skip a human approval, or reach a side effect the customer's own request could not.

## Customer-reachable (through the model's tool calls)

| Path | Effect | Authorised by | Human step | Audit | Tests |
|---|---|---|---|---|---|
| `request_refund` (`agent/tools.py`, `domain/refund_service.py`) | `refund_ledger` row: `approved` (standard: own order, delivered, at most 14 days, at most EUR 50) or `pending_approval` (anything else) | the session's `customer_id` from the verified JWT (`TurnContext`); the tool has no identity argument; ownership in the SQL `WHERE` with a row lock | pending: a named approver redeems the code (SA-03). Approved: listed in the review queue until an approver marks it reviewed or reverses it (SA-19) | `refund.request` | `test_idor_prevention.py::test_request_refund_on_foreign_order_creates_nothing`, `::test_every_order_tool_treats_a_foreign_order_as_missing`, `test_refund_service.py`, `test_admin.py::test_auto_approved_refunds_wait_for_a_human_review` |
| `reschedule_delivery_slot` (`domain/booking_service.py`) | books a free slot for the customer's own order, releasing its previous one | as above (own order in SQL, slot row locked) | **none** (a slot change is reversible and touches only the customer's own delivery; stated trade-off) | `slot.reschedule` | `test_idor_prevention.py::test_reschedule_foreign_order_is_not_found_and_slot_untouched`, `test_tools.py::test_reschedule_outcomes` |
| Approval notice (`agent/notifier.py`) | outbox notice (token SHA-256 only) and approver mailbox letter (plaintext code), both mode 0600 | only after a `pending_approval` row was written | it *is* the human step | `refund.request` detail | `test_tools.py::test_outbox_notifier_writes_simulated_mail`, `::test_outbox_file_is_owner_only`, `test_admin.py::test_outbox_lists_simulated_notices` |
| Read-only tools (`lookup_order`, `evaluate_refund`, `list_free_slots`) | none | own order in SQL; the slot list is shared inventory and names nobody | n/a | tool log line | `test_idor_prevention.py::test_foreign_order_lookup_equals_missing_order`, `::test_the_slot_list_is_shared_inventory_and_names_no_customer_or_order` |

The model never sees an approval code: the tool result says only that a person will review the request, the reply
for a refund turn is written by code, and the output filter blocks token-shaped strings, secrets, prompt text and
foreign customer ids, failing closed to a hand-off (`agent/output_filter.py`, `test_output_filter.py`).

## Approver-only (port 8022, never proxied by nginx)

| Path | Effect | Authorised by | Audit (`actor` = approver id) | Tests |
|---|---|---|---|---|
| `POST /api/v1/approvals/redeem` | pending refund -> approved, token spent; push `approval_decided` to the chat | approver token (HS256, own key, audience `p2v2-approver`, id on `P2V2_APPROVER_IDS`) AND the code from the mailbox | `approval.redeem` | `test_approvals.py::test_redeem_records_the_approver`, `::test_only_a_listed_approver_token_is_accepted`, `::test_ten_concurrent_redeems_exactly_one_approved` |
| `POST /api/v1/admin/refunds/{id}/reject` | pending -> rejected, token spent; push | approver token | `approval.reject` | `test_admin.py::test_reject_pending_refund_spends_its_token` |
| `POST /api/v1/admin/refunds/{id}/reissue` | new code for a pending refund | approver token | `approval.reissue` | `test_admin.py::test_reissue_replaces_the_lost_token` |
| `POST /api/v1/admin/refunds/{id}/reviewed` | auto-approved refund marked reviewed | approver token | `approval.review` | `test_admin.py::test_auto_approved_refunds_wait_for_a_human_review` |
| `POST /api/v1/admin/refunds/{id}/reverse` | auto-approved refund (marked `auto_approved`) -> `reversed`, with `reversed_by`/`reversed_at`; the reviewer is kept (also after a review); a repeat answers 409 "refund already reversed"; the order stays blocked, so asking again answers "already exists". No live push: the chat that was told "Refund recorded" is not notified. Payout is simulated; in production this is where the payout is held or clawed back | approver token; only rows the rules approved (409 otherwise) | `approval.reverse` (actor) | `test_admin.py::test_a_reviewer_reverses_an_auto_approved_refund`, `::test_a_reversed_refund_is_not_granted_again_by_asking_again` |
| `GET /api/v1/admin/outbox` | none (reads notices; hashes only) | approver token; refused if the read cannot be audited | `admin.outbox_read` | `test_admin.py::test_an_outbox_read_that_cannot_be_audited_is_refused`, `::test_a_legacy_notice_with_a_plaintext_token_is_served_without_it` |

Failed approver credentials meet the throttle (per address, per credential, global); a valid approver is never
locked out by others' failures (SA-21, `test_auth_throttle.py::test_a_valid_approver_is_never_locked_out_by_failures`).

## Session and channel state

| Path | Effect | Authorised by | Audit | Tests |
|---|---|---|---|---|
| `POST /api/v1/sessions/demo` | issues a session JWT, stores its `jti` | local demo only (`P2V2_DEMO=1` on a loopback listener), per-address limit | `session.demo_login` | `test_startup_safety.py::test_demo_mode_only_on_loopback`, `test_demo_limits.py::test_demo_logins_are_limited_per_address` |
| `POST /api/v1/sessions/refresh` | rotates the `jti` (the old token stops working) | the current session JWT | `session.refresh` | `test_session_revocation.py::test_a_refresh_retires_the_token_it_replaced` |
| `POST /api/v1/sessions/logout` | marks the session revoked | the current session JWT | `session.logout` | `test_session_revocation.py::test_logout_revokes_the_session` |
| WhatsApp webhook (`POST /api/v1/webhooks/whatsapp`) | `webhook_events` row (customer id, keyed sender HMAC, masked text), then a chat turn | HMAC-SHA256 over the body | `webhook.attempt`, `chat.turn` | `test_whatsapp_webhook.py`, `test_whatsapp_privacy.py::test_receipt_stores_customer_id_sender_hmac_and_masked_text_only` |
| `POST /api/v1/webhooks/whatsapp/simulate` | as above, signed by the server | local demo only, per-address limit, 4,000-character body cap | as above | `test_demo_limits.py::test_the_simulator_shares_the_limit_and_caps_the_text` |
| Chat turn (`agent/turn.py`) | masked messages, Redis rate/budget counters (keyed by customer or session) | session JWT whose `jti` is current | `chat.turn` | `test_tenant_keys.py::test_every_turn_key_names_its_customer_or_its_session`, `test_guard_pipeline.py::test_turns_are_limited_per_session` |
| Retry worker (`channels/retry_worker.py`) | re-runs stored webhook events; redacts processed and dead rows | stored, signed events only | `webhook.attempt` | `test_whatsapp_webhook.py::test_row_whose_attempts_keep_dying_becomes_dead_without_running` |
| Wolf score cache (`agent/guard_scoring.py`) | Redis key `{prefix}:guardscore:{session_id}:{revision}:{sha256 of the exact text}`, value the score; never the text. TTL: a session token's longest life | a chat or WhatsApp turn that reaches Wolf | none (cache only) | `test_guard_scoring.py` |
| LLM judge verdict cache (`agent/judge_scoring.py`) | Redis key `{prefix}:judgeverdict:{session_id}:{prompt sha256}:{model}:{sha256 of the exact text}`, value `<verdict>:<category>`; parsed verdicts only, never the text or a failure. TTL: a session token's longest life | a live turn that reaches the judge | none (cache only) | `test_llm_judge_graph.py` |

## Known gaps (stated, not fixed)

- `reschedule_delivery_slot` has no confirmation step (own order, reversible).
- A standard refund (EUR 50 or less, own order) is recorded before a human sees it; the review queue is after the fact.
- The e-mail path is v1's ticket pipeline (read-only tools, drafts only, v1 masking); it writes no v2 state.
- No retention job: stored masked customer text (`messages`, `webhook_events`, `audit_log`, and the approval outbox and
  mailbox files) is never deleted; there is no purge job, TTL or per-customer erase. How long to keep it is a data
  decision for John (README-v2, Limitations). Redis keys expire.
- The Wolf score cache key holds an unkeyed SHA-256 of the raw message, so a short message can be confirmed offline by
  anyone who can read Redis (`docs/v2/KNOWN_ISSUES.md`).
