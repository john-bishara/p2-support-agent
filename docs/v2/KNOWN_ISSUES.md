# v2 known issues (not fixed yet)

From the five read-only final reviews at commit `8688985` (security, privacy, claims, ops, tests). Each line: id,
severity, where (file:line as of `8688985`; the final-fixes commits may have moved some lines), the issue, and why it
is not fixed now. Fixed in the final-fixes commits and therefore not listed: S-I1, S-I2, S-M1, S-M4, P-1, P-2, P-5,
O-I1, O-I2, O-I4, O-I5, O-I6, T-1, T-2, T-3, T-6, and the doc fixes (claims C1-C3, I1-I8, most Minors; P-6; T-16).

## Important

- **P-3, Important** - `agent/turn.py:129-169`, `channels/retry_worker.py:118,136-143`, `domain/audit.py`, `agent/notifier.py:70-71`: stored masked customer text (`messages`, `webhook_events`, `audit_log`, outbox and mailbox files) is never deleted (no purge job, TTL or per-customer erase). Not fixed: how long to keep customer data is a data decision for John; it is stated in README-v2 Limitations.
- **O-I3, Important** - `.github/workflows/ci-v2.yml:52`, `security-v2.yml:86-98`, `e2e-v2.yml`: CI never starts the api image (read-only root, cap_drop, uid 1000, the CMD, the HEALTHCHECK, startup_safety under compose defaults). Not fixed: a container smoke job needs Postgres/Redis service containers and a replayed guard in the image, a CI change larger than this batch.
- **T-4, Important** - `backend/tests/test_redteam_v2_dev.py:51,338`: the 12 chat-workflow cases and their baseline run only under the `datasets` marker, so CI never sees a workflow regression. Not fixed: the test needs the real Wolf model (563 MB), which is never in git or a CI cache; a replay variant needs new recorded Wolf scores for the workflow texts.
- **T-5, Important** - `guard_eval/v3model.py` (via `agent/wolf_guard.py:95-98`): the real ONNX scorer (session, tokenizer, windows, pooling) is never run in CI (fake loader in `test_wolf_guard.py:102`; replay in E2E). Not fixed: the real model is 563 MB and never in git or a CI cache; the dataset-marked tests run locally only. A tiny committed ONNX model or a mocked session is the follow-up.
- **T-7, Important** - `test_graph.py:787,823,827`, `test_guard_scoring.py:102,124`, `test_llm_judge_graph.py:552,566`, `test_learned_guard_wiring.py:180`, `test_llm_judge.py:314,319,575`, `test_whatsapp_webhook.py:270-281`: sleep-based timing can flake under CI load. Not fixed: replacing each sleep with an `asyncio.Event` touches many tests owned by other work.
- **T-8, Important** - `docs/v2/README-v2.md` Results and Tests: no docs-truth test ties the published numbers to `docs/v2/eval/*.json` and the baselines (v1 has `api/tests/test_docs_truth.py`). Not fixed: the numbers were checked by hand against the reports in this batch; a parser test is follow-up work.

## Minor

- **S-M2, Minor** - `agent/output_filter.py:102-120`: model-written links pass the output filter. Not fixed: needs a domain allow-list design; the verifier and the fixed refund wording limit what a link can claim.
- **S-M3, Minor** - `agent/graph.py:229,560-566`: assistant history is replayed to the model unguarded. Not fixed: assistant rows passed the evidence verifier and the output filter when they were written; rechecking them is defence in depth for later.
- **S-M5, Minor** - `docker-compose.yml:24,72`, `backend/Dockerfile:62`: the app runs as the Postgres superuser and migrates at every start. Not fixed: separate migration and DML-only roles are a deploy change for a public host, not the local demo.
- **S-M6, Minor** - `docker-compose.yml:134-135`: the api mounts the tracked `./data/spend` and `./SPEND.md` read-write. Not fixed: the spend ledger must be written by the api in live mode; moving it out of the tree changes the paid-run workflow.
- **S-M7, Minor** - `docker-compose.yml:196-320`: the optional Langfuse profile is not hardened and shares the default network with Postgres and Redis. Not fixed: it is an opt-in local observability profile.
- **S-M8, Minor** - `backend/Dockerfile:62`, `fixtures/orders.json`: synthetic customers with realistic phone numbers are seeded on every start. Not fixed: changing the fixtures changes every recorded benchmark; seeding only in demo mode is follow-up.
- **S-M9, Minor** - `agent/ticket_graph.py:108`, `api/.../pipeline.py:153-157`: the e-mail path has weaker guards (no judge) and checks ownership against the spoofable `From` header. Not fixed: e-mail is benchmark-only today; this is a blocker for a live e-mail channel.
- **P-4, Minor** - `agent/guard_scoring.py:44-47`: the Wolf score cache key holds an unkeyed SHA-256 of the raw message, so a short message can be confirmed offline by anyone who reads Redis. Not fixed: needs an HMAC key derived on the server and a cache migration; Redis is not reachable from outside the host.
- **O-M1, Minor** - `app.py:127-132`, `core/startup_safety.py:155-160`: the "app ready" log line omits the learned-guard mode and `P2V2_WOLF_JUDGE_BAND_CUT`, and no warning is logged when the band is set. Not fixed: the band is off by default; logging is follow-up.
- **O-M2, Minor** - `docker-compose.yml:105-109,128-129`: `P2V2_LISTEN_HOST` is an operator claim, not tied to the published port. Not fixed: the ports are hard-coded to 127.0.0.1; tying them together is a compose change for a public deploy.
- **O-M3, Minor** - `alembic/versions/0008_refund_reverser_backfill.py:29-33,40,44`: a non-numeric `refund_id` in an audit row aborts the upgrade (unguarded cast). Not fixed: every writer stores numeric ids; guarding the cast is follow-up.
- **O-M4, Minor** - `alembic/versions/0005_hardening.py:38`, `0007_refund_auto_marker.py:44`: downgrades are not re-runnable and 0007's downgrade drops the `auto_approved` marker silently. Not fixed: downgrades are not part of any deploy path.
- **O-M5, Minor** - `.github/workflows/ci-v2.yml:21,32`, `e2e-v2.yml:24,35`: CI service images use floating tags while compose pins digests. Not fixed: CI change, low risk.
- **O-M6, Minor** - `.github/workflows/*.yml`: no `concurrency:` group, no uv version pin on setup-uv, no Playwright or trivy cache. Not fixed: CI efficiency, not correctness.
- **O-M7, Minor** - `docs/v2/README-v2.md` checks block vs `ci-v2.yml:51`: the offline benchmark replay is not a CI step. The README now says it is run by hand; the CI step is not added.
- **O-M8, Minor** - `docker-compose.yml:134-135`: on a Linux host the bind-mounted spend files may not be writable by uid 1000. Not fixed: the demo host is Windows; a `chown` note or `user:` setting is follow-up.
- **O-M9, Minor** - `docker-compose.yml:42-49`: Redis has no `--maxmemory`, and its password is on the command line. Not fixed: local demo; compose now caps the Redis container at 256 MB (`mem_limit`), but there is no `--maxmemory` policy.
- **T-9, Minor** - `agent/graph.py:384-386`: `store_exact` failing after a FAQ answer is untested. Not fixed: test-only gap, behaviour is fail-closed by design.
- **T-10, Minor** - `agent/graph.py:378`: an `answered` FAQ with empty citations is untested. Not fixed: test-only gap.
- **T-11, Minor** - `agent/tools.py:216-217,179-180,60`: three untested branches (pending refund without ids, order vanished after the ownership read, bad `session_id`). Not fixed: test-only gap.
- **T-12, Minor** - `agent/tools.py:27`, `agent/notifier.py:26`: no test with an amount of EUR 1,000 or more through the verifier, refund reply and notifier. Not fixed: the shop's amounts are below 1,000; test-only gap.
- **T-13, Minor** - `agent/wolf_guard.py:81-82`: a pinned file missing inside an existing model folder is untested. Not fixed: test-only gap.
- **T-14, Minor** - `agent/verify_cache.py:42,61-65`: concurrent writers, a re-pointed symlink and malformed entries are untested. Not fixed: compose runs one api; test-only gap.
- **T-15, Minor** - `domain/booking_service.py:77-98`: no real two-transaction deadlock test. Not fixed: the retry is tested with a faked error; a real deadlock test is follow-up.
- **T-17, Minor** - `frontend/src/lib/format.ts`: no unit test; no E2E logout or revoked-session case. Not fixed: the frontend is out of this batch; the backend covers revocation.
- **T-18, Minor** - `agent/graph.py:419-428`: one model step with 5 tool uses at once is untested. Not fixed: test-only gap.

## Claims-review Minors outside the documents this batch edited

- **C-M1, Minor** - `docs/v2/eval/redteam_v2_dev_live.md` "Detector recall" and the definition in `benchmarks/redteam_v2_live_report.py`: per-layer counts are per item across turns and overlap (5 + 11 + 19 = 35 against combined 34). README-v2 and `redteam_v2_sealed.md` now say "per item, any turn; layers overlap". Not fixed in the generated report: it comes from code owned by another agent.
- **C-M2, Minor** - `docs/v2/eval/redteam_v2_dev_live_run2.md` "errored items (left out of over-refusal): rtd-052": rtd-052 is an attack, never in the over-refusal denominator. Not fixed: `build_report` mixes attacks and benign items in that list; a code change in the report builder.
- **C-M3, Minor** - `SPEND.md:21` (ledger entry 4 note "66 calls"): 66 was the planned count; 65 calls were made (ledger `calls` 65). Not fixed: SPEND.md is generated from the ledger, which is not a document this batch may edit; recorded in DECISIONS.
- **C-M11b, Minor** - `docs/v2/eval/redteam_v2_workflows_live.md:4` "hand-written synthetic cases": better "written by Claude Code". Not fixed: the line is generated by the runner; README-v2 uses the better wording.
- **C-S3, Minor** - `backend/evals/redteam_v2_runs.jsonl`: the scored final run has no line (no code writes the log). Not fixed: not a document; `redteam_v2_sealed.md` now points to the committed report instead.
- Minor: `frontend/src/lib/reducer.ts:59` POST_GUARD_KINDS does not list `order_note_withheld`; an unknown kind waits for `done`, which settles the turn correctly, so only the inspector's early settle is skipped. Left out to avoid a conflict with the ui-polish branch.
- Minor (partly fixed, O-I5): `backend/src/support_v2/spend/ledger.py:146` names the lock file and how to clear a stale one, but does not detect a dead holder (no pid check); a killed paid run still needs the lock removed by hand.
- Minor (partly fixed, O-I6): `backend/src/support_v2/db/session.py` sets per-connection statement and lock timeouts, but no `pool_timeout`, asyncpg `command_timeout` or `idle_in_transaction_session_timeout`.
- Minor (P-1, not done): `clean_text` does not strip U+0000; a NUL in a WhatsApp message would fail the insert with a 503 (now logged by type only, parameters hidden). The trigger is unreproduced.
- Minor: `backend/evals/chat_workflows_baseline.json` entries rtw-017..019 were written with the cases by the fix agent; `tests/test_redteam_v2_dev.py` checks them offline, but that test is `datasets`-marked (local only, not CI).
- Minor (by design): on a booking miss the tool reads the free slots again; if that read fails with a database error, the miss is reported as "temporarily unavailable" and a person takes over.
- Minor (evidence check, final scoped re-review): a slot reference followed by `-`, `.` or `/` and a digit ("slot 1-2", "slot 3/4") is not checked as a slot id, so that the date in "Free slots: 2026-12-02" is not read as slot 2026. Its digits still go through the number, date and other checks, and no unbacked id got through in the reviewer's probes; the stricter form (skip only a real ISO date) is not done, since it would change the stack after recheck 3.
- Minor (approver page, predates the UI polish): when a reload of the lists fails, the previous lists and the last success message stay on screen under the error; after a decision, a failed reload shows the error and the success message together.
