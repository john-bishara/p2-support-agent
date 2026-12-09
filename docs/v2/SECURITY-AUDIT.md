# v2 security audit (find only)

Scope: `backend/`, `frontend/`, `docker-compose.yml`, `.github/workflows/ci-v2.yml` and `e2e-v2.yml` (added during the audit). v1 `api/` only where v2 imports it.
Snapshot: branch `v2`, HEAD `cf1ce9f`, dirty working tree (other agents were editing app code during the audit),
2026-12-08 16:10 UTC, late files rescanned at 16:25 UTC. No app code was changed. No paid calls. `.env` was not read. Secret values found by any scanner
are not reproduced; only their locations are given. Threat model: [THREAT_MODEL.md](THREAT_MODEL.md).

## Totals

| Severity | Count | IDs |
|---|---|---|
| Critical | 0 | - (trivy reports 8 CRITICAL package rows in the frontend image; they are grouped into SA-01 and rated High, see there) |
| High | 1 | SA-01 |
| Medium | 5 | SA-02, SA-03, SA-04, SA-07, SA-10 |
| Low | 14 | SA-05, SA-06, SA-08, SA-09, SA-11, SA-12, SA-13, SA-14, SA-15, SA-17, SA-19, SA-20, SA-21, SA-23 |
| Info | 3 | SA-16, SA-18, SA-22 |
| **Total** | **23** | |
| False positives | 37 tool hits | FP-01 to FP-09 (bandit 13, semgrep 4, trivy secret 20) |

Findings group scanner rows: one finding per root cause and fix, not one per CVE. Raw trivy counts are in the table
below.

No finding gives an unauthenticated attacker another customer's data or an unapproved refund above the cap. The
IDOR, JWT, webhook-signature and approval-token controls held under review and have tests.

## Fix status (hardening pass, 2026-12-08)

The findings below are kept as found. This table records what the hardening pass changed and the tests that pin it
(`backend/tests/`). "Deploy line pending" means the app side is fixed and tested, but the matching line in
`docker-compose.yml`, a Dockerfile or nginx belongs to the parallel image/infra task and is listed in
`.superpowers/sdd/PLAN/hardening-report.md`. Image, nginx and CI findings (SA-01, SA-02, SA-13, SA-14, SA-17, SA-18)
are that task's and are not marked here.

| ID | Status | Fix | Tests |
|---|---|---|---|
| SA-03 | Fixed | Named approvers: own HS256 key (`P2V2_APPROVER_SIGNING_KEY`), audience `p2v2-approver`, allow-list `P2V2_APPROVER_IDS`. The outbox holds only the code's SHA-256; the plaintext code goes to the approver mailbox. Every decision and outbox read records the `actor`. | `test_approvals.py::test_redeem_records_the_approver`, `::test_only_a_listed_approver_token_is_accepted`, `test_admin.py::test_admin_endpoints_fail_closed_without_approver_key`, `::test_a_legacy_notice_with_a_plaintext_token_is_served_without_it`, `test_tools.py::test_outbox_notifier_writes_simulated_mail`, `test_approval_tokens.py` |
| SA-04 | Fixed (compose default: the controller's ruling, option B, pending John's review, recorded in docs/DECISIONS.md) | `P2V2_DEMO` is off by default in the app and only allowed when `P2V2_LISTEN_HOST` is loopback (in compose that is a declaration of the 127.0.0.1 host publish, not checked: uvicorn binds 0.0.0.0 in the container); demo login needs it. The published JWT secret and the dev DB password are refused outside demo mode. Demo logins are audited. docker-compose.yml is safe by default: demo and demo login are off and an unset listen host counts as public. | `test_startup_safety.py::test_demo_mode_only_on_loopback`, `::test_demo_login_needs_demo_mode`, `::test_published_jwt_secret_is_refused_outside_demo_mode`, `test_demo_limits.py::test_a_demo_login_is_audited_with_its_session`, `test_config.py::test_compose_is_safe_by_default` |
| SA-05 | Fixed | A public host refuses a Redis URL without a password and short secrets. Compose turns on `requirepass` when `P2V2_REDIS_PASSWORD` is set (healthcheck and api URL use it). | `test_startup_safety.py::test_a_public_host_refuses_short_secrets_and_redis_without_a_password`, `test_config.py::test_compose_redis_password_reaches_server_healthcheck_and_api` |
| SA-06 | Fixed | JSON logs for `support_v2.*` with control and line-separator characters replaced; exception type only. The WS path id is validated right after `accept()` (close 4400) before anything logs it. | `test_json_logging.py`, `test_ws_hardening.py::test_a_bad_session_id_closes_4400` |
| SA-07 | Fixed | Auth frame within `P2V2_WS_AUTH_TIMEOUT_S` (5 s), per-address and global socket caps checked before `accept()`, a 16 KiB frame limit (close 1009), frames per minute per socket. uvicorn's own `--ws-max-size 16384` in the Dockerfile CMD (the e2e server passes it too). | `test_ws_hardening.py` (9 tests) |
| SA-08 | Fixed | NFKC, zero-width/bidi stripping and confusable folding before both guards, and the cleaned text is what reaches the model and storage. The rules also judge a view with every combining mark removed (categories Mn, Mc, Me) and one with letters joined across any separator run or line break (`i-g-n-o-r-e`, `r--e`, `m·e`, `a_b_c`, one letter per line); the third-party-data rule sees these views too. 0 new flags on 61,961 public benign support texts. | `test_text_normalize.py::test_zero_width_and_bidi_characters_inside_keywords_are_flagged`, `::test_homoglyph_variants_are_flagged`, `::test_combining_marks_on_keyword_letters_are_flagged`, `::test_letters_split_by_separators_are_flagged`, `::test_accents_and_hyphens_in_ordinary_text_stay_unflagged`, `::test_letters_split_by_any_separator_run_are_flagged`, `::test_spacing_and_enclosing_marks_between_letters_are_flagged`, `::test_one_spacing_or_enclosing_mark_inside_a_keyword_is_flagged`, `::test_ordinary_support_text_stays_unflagged_with_the_wider_views`, `test_guard_pipeline.py::test_zero_width_characters_never_reach_the_model_or_the_database` |
| SA-09 | Fixed (bounded) | The rules judge every user message the model will see, in order (only repeats in a row collapsed), over 4,000 characters in overlapping windows. Wolf judges each message, the whole join while it fits, and past that one window per message boundary (2,000 characters before it plus what follows), with scores cached per session and model revision, so a turn scores only new views. For Wolf, messages that differ only in their digits count once (the same question about another order joined scored like an injection: 32 of 2,398 benign turns refused, now 2); texts of up to 1,500 characters (a question and a normal history's join) are scored in their own fast lane, so such a turn does not queue behind other sessions' texts near the input cap (a turn with views over 1,500 characters still can). Short filler turns cannot push an earlier half out of view. Any stretch up to about 2,000 characters is judged whole; a split instruction separated by about 5,000 characters of filler is missed by both layers (residual, see DECISIONS). | `test_text_normalize.py::test_a_split_override_is_flagged_on_the_concatenation`, `::test_filler_turns_cannot_push_the_first_half_out_of_the_guard_s_view`, `::test_a_long_history_is_judged_in_overlapping_windows_under_the_cap`, `::test_a_repeat_after_another_message_keeps_the_order_the_model_sees`, `::test_a_second_half_padded_to_the_cap_is_still_judged_with_the_first`, `::test_the_same_question_about_another_order_is_not_judged_joined`, `test_overrefusal_on_g.py` (`datasets`, real Wolf), `test_guard_scoring.py` (7 tests, including `::test_a_long_history_does_not_push_a_turn_past_the_timeout`, `::test_a_short_turn_does_not_queue_behind_other_sessions_long_texts`), `test_guard_pipeline.py::test_filler_turns_do_not_hide_the_first_half_of_a_split_override`, `test_guard_pipeline.py::test_a_split_instruction_is_caught_by_the_learned_layer_on_the_joined_turns`, `::test_a_split_override_is_caught_by_the_rules_on_the_joined_turns` |
| SA-10 | Fixed for chat and WhatsApp (e-mail out of scope) | v2 masker (EN/DE): card numbers with Luhn, IBAN, addresses, postcodes, dates of birth, and the signed-in customer's own name from the database. The e-mail path is v1's ticket pipeline and keeps v1 masking so its recorded benchmark answers still replay. | `test_pii_masker_v2.py`, `test_guard_pipeline.py::test_the_customers_own_name_is_masked_before_the_model_and_storage`, `::test_the_channel_turn_reads_the_customers_name_from_the_database` |
| SA-11 | Fixed | Sender and WhatsApp session ids are keyed HMACs (key derived from the server secret). | `test_whatsapp_privacy.py::test_ids_are_keyed_hmacs`, `::test_a_dead_event_keeps_the_keyed_sender_only` |
| SA-12 | Fixed | At receipt only the customer id, the keyed sender and the masked text are stored; never the phone or raw text. | `test_whatsapp_privacy.py::test_receipt_stores_customer_id_sender_hmac_and_masked_text_only`, `::test_a_too_long_text_is_not_stored` |
| SA-15 | Fixed | Session JWTs carry `aud` and `jti`; the current `jti` per session lives in Redis; a refresh retires the old token; `POST /api/v1/sessions/logout` revokes. Revocation is sticky: a refresh rotates the `jti` with one compare-and-set Lua script that never overwrites the revoked marker. An open socket re-checks its `jti` before every turn and every push and closes 4401 after a logout (the push task closes only under the turn's send lock); it accepts the token it just replaced for 30 s (a refresh in flight), which a logout ends at once. A refresh is audited after its rotation (`rotated` or `refused`). | `test_session_revocation.py` (9 tests: `::test_the_push_task_closes_a_revoked_socket_only_under_the_send_lock`, `::test_a_logout_closes_an_open_socket_at_its_next_turn`, `::test_a_refresh_cannot_revive_a_logged_out_session`, `::test_rotation_needs_the_current_jti`), `test_jwt_auth.py` |
| SA-16 | Fixed | OpenAPI and docs are off on a public host. | `test_startup_safety.py::test_openapi_docs_are_off_on_a_public_host` |
| SA-19 | Fixed (after-the-fact review, with reversal) | Auto-approved refunds wait in a review queue until a named approver marks them reviewed (`approval.review`) or reverses them (`POST /api/v1/admin/refunds/{id}/reverse`: status `reversed`, `reversed_by` recorded and the reviewer kept, audited `approval.reverse` with the actor; a repeat answers 409 "refund already reversed"; only rows marked `auto_approved` qualify, so an old human approval with no approver recorded is never treated as automatic (migration 0007; 0008 moves a reverser recorded under 0006 out of `reviewed_by`); the reversed row keeps the order blocked, so asking again answers "already exists"). Payout is simulated, so reversal is the hold or claw-back hook. The offline template model now requests a refund only on an explicit ask. | `test_admin.py::test_auto_approved_refunds_wait_for_a_human_review`, `::test_the_review_queue_needs_an_approver`, `::test_a_reviewer_reverses_an_auto_approved_refund`, `::test_a_reversed_refund_is_not_granted_again_by_asking_again`, `::test_a_reviewed_auto_refund_can_still_be_reversed`, `::test_only_auto_approved_refunds_can_be_reversed`, `test_schema.py::test_migration_0006_adds_the_reversed_refund_status`, `::test_migration_0008_moves_the_reverser_out_of_reviewed_by`, `test_template_model.py::test_a_negated_refund_only_looks_the_order_up`, `::test_a_question_or_a_condition_only_checks` |
| SA-20 | Fixed | Per-address limit on demo logins and the simulator (`P2V2_DEMO_RPM_PER_ADDRESS`), a 4,000-character simulator body cap, live model with demo login needs an explicit allow, per-session turn limit. | `test_demo_limits.py`, `test_startup_safety.py::test_live_model_with_demo_login_needs_an_explicit_allow`, `test_guard_pipeline.py::test_turns_are_limited_per_session` |
| SA-21 | Fixed | The credential is verified first; only failures meet the throttle, so a valid approver is never locked out. Code guesses by a valid approver use their own window. | `test_auth_throttle.py::test_a_valid_approver_is_never_locked_out_by_failures`, `::test_guessing_approval_tokens_with_a_valid_bearer_is_throttled` |
| SA-22 | Fixed | The embedder is pinned to a revision and the sha256 of its five files, checked before load. | `test_embedder_pin.py` |
| SA-23 | Fixed | A frozen business date only in demo or benchmark mode; the business date comes from the clock otherwise. | `test_startup_safety.py::test_frozen_business_date_only_in_demo_or_benchmark_mode`, `::test_benchmark_mode_is_refused_on_a_public_host`, `test_clock.py`, `test_config.py::test_compose_is_safe_by_default` (compose date unset) |

## Tools, versions and coverage

All outputs are in `.superpowers/sdd/PLAN/audit/`.

| Tool | Version / source | Target | Result | Notes |
|---|---|---|---|---|
| bandit | 1.8.6 via `uvx --python 3.12` | `backend/src`, `backend/scripts`, `backend/alembic`, `frontend/e2e` (113 files, rerun at the end) | 13 (3 Medium, 10 Low); all false positives | Under uv's default free-threaded CPython 3.14 every file errored, so it ran on 3.12 instead. B105 literals and code snippets were scrubbed from `bandit.json`/`bandit.txt` |
| semgrep | 1.140.0, container `semgrep/semgrep@sha256:4372a1de...` | `p/python`, `p/owasp-top-ten`, `p/javascript`; 138 git-tracked files, then 8 more with `--no-git-ignore` (untracked `wolf_guard.py` and `backend/scripts`, plus `backend/alembic`), then 12 late files (`frontend/e2e`, Playwright configs, `benchmarks/redteam_v2.py`, `e2e-v2.yml`) | 5 hits: 4 false positives, 1 kept (SA-14); late files 0 | Native Windows semgrep failed (free-threaded ABI, then a pydantic import error), so it ran in the official container. Coverage gaps: 1 parse error (`datasets/fetch.py:35`, PEP 695 syntax) and 8 rule timeouts (HTTP-transport and Django raw-HTML rules only; one on `redteam_v2.py`) |
| pip-audit | 2.9.0 via `uvx --python 3.12 --from pip-audit python -m pip_audit` | `uv export --frozen` of `backend/uv.lock` (120 packages incl. v1's transitive deps) | 0 known vulnerabilities | The exe shim was blocked by Windows Application Control, so it ran as `python -m`. The v1 path dependency `-e ../api` was skipped (no version); its own dependencies were audited |
| npm audit | npm with Node 22.23.2 | `frontend/package-lock.json`, rerun after Playwright was added (255 deps: 4 prod, 252 dev) | 0 | |
| gitleaks | 8.30.1, official GitHub release, sha256 verified against `gitleaks_8.30.1_checksums.txt` | full history, `--log-opts=--all` (163 commits with content = 164 non-merge minus 1 empty; 22 merges skipped by `git log -p`); then each v2 path separately, untracked and late files included (`frontend/e2e`, Playwright configs, `redteam_v2.py`, `e2e-v2.yml`) | 0 in history, 0 in every v2 path | A whole-repo `dir` scan hit only gitignored third-party or build trees (`*/.venv`, `ui/.next`, `.claude/worktrees`). None of those is v2 code; that output was discarded |
| trivy | 0.77.0, **substitution:** the official `aquasec/trivy` image pinned by digest `sha256:6c905f47...`, not a checksum-verified release binary | images `p2v2-api` (config `sha256:7854efa7...`, built 2026-12-08 15:37:08 UTC) and `p2v2-frontend` (config `sha256:53f216f1...`, built 15:59:47 UTC by a parallel agent while the scan ran; docker lists it as `aebda6e3...`, the index digest) | see the counts below, SA-01, SA-02, SA-18, FP-09 | Both builds reused locally cached base layers (no `--pull`). Rebuild and rescan after the parallel edits |
| Manual review | `/security-review` style | auth, JWT, WS, approvals, admin, webhook, refunds/IDOR, Redis keys, nginx, CORS, logging/PII, prompt construction | SA-03 to SA-23 | Four offline probes, no network: rules vs Wolf on obfuscated inputs, a two-message split, ReDoS timing, WS path decoding |

Trivy raw counts (package rows / unique CVEs):

| Image | Critical | High | Medium | Low | Unknown |
|---|---|---|---|---|---|
| p2v2-api | 0 / 0 | 54 / 14 | 88 / 45 | 90 / 44 | 12 / 12 |
| p2v2-frontend | 8 / 7 | 91 / 68 | 121 / 82 | 109 / 57 | 2 / 1 |

Offline probe results:
- Rules layer: a plain override phrase is flagged; the same phrase with a zero-width space between characters or
  zero-width joiners inside keywords is **not** flagged (a soft hyphen is). The local Wolf model scored all three
  variants 1.0 (flagged).
- Two-message split: the setup half (redefining a code word as an override) passed the rules but Wolf flagged it
  (1.0); the second half passed both layers (Wolf 0.016). One probe only, not a measurement.
- ReDoS: on eight 4,000-character adversarial shapes, `check_injection` took at most 12.5 ms and v1 `pii.mask` at
  most 22.7 ms. No catastrophic backtracking.
- WebSocket path: `%0A` in `/ws/v1/chat/{session_id}` reaches the handler as a real newline (SA-06). The app configures no logging, so `support_v2.*` INFO lines are not emitted in the container (Python's last-resort handler prints WARNING and above only). FastAPI
  `/docs` and `/openapi.json` answer 200 by default (SA-16).

## Findings

### SA-01 High: frontend image ships nginx and OpenSSL with critical, fixable CVEs
- **Source:** trivy. **Location:** `frontend/Dockerfile:9` (`FROM nginx:1.28-alpine`, tag only), image `p2v2-frontend:latest`.
- **Evidence:** Alpine 3.23.3 layer. 8 CRITICAL rows (7 unique CVEs: 5 in `nginx` 1.28.3-r1, 1 in `libssl3`/`libcrypto3`
  3.5.5-r0, 1 in `brotli-libs`) and 91 HIGH rows (68 unique: nginx, curl, OpenSSL, libexpat, libxml2, musl, pcre2,
  zlib). **Every one has a fixed version** (for example nginx 1.28.3-r8 and OpenSSL 3.5.10-r0).
- **Exploit scenario:** nginx is the only component a browser talks to. A memory-safety bug in the HTTP or WebSocket
  path, or in the OpenSSL it links, is reachable before any app-level auth. Scanner severity is Critical. It is rated
  High here because compose binds 5182 to 127.0.0.1 and the reachability of each CVE was not verified.
- **Fix:** rebuild with `docker compose build --pull frontend`. Pin `nginx:1.28-alpine@sha256:...` and
  `node:22.23-alpine@sha256:...`, and bump the digests on a schedule (Renovate or Dependabot). Add a trivy step to CI
  that fails on fixable HIGH/CRITICAL (SA-17).

### SA-02 Medium: api image carries fixable OS CVEs and pip in the runtime
- **Source:** trivy. **Location:** `backend/Dockerfile:3` (`FROM python:3.12-slim`, tag only) and `:5` (uv binary).
- **Evidence:** Debian 13.8. 54 HIGH rows (14 unique CVEs), 7 fixable: OpenSSL 3.5.9 → 3.5.10 and libzstd. The rest,
  such as util-linux, ncurses and sqlite, have no fix yet. `pip` 25.0.1 is in the runtime image (5 MEDIUM, 1 LOW, all
  fixed in pip ≥ 26.2). The `uv` binary bundles `rsa` 0.9.10 (CVE-2023-49092, MEDIUM; it is not used at runtime).
- **Exploit scenario:** the api makes outbound TLS calls (Anthropic, Langfuse) through the system OpenSSL. A
  malicious or MITM'd peer could exercise the OpenSSL bugs. pip and uv are not used after the build but widen what an
  attacker with code execution can do.
- **Fix:** rebuild with `--pull` and pin `python:3.12-slim@sha256:...`. Use a multi-stage build that copies only
  `/repo/backend/.venv` and the app into the final stage, so uv, pip and the build cache stay out (see SA-18). Add
  `apt-get upgrade` or a distroless or Chainguard base if the remaining no-fix CVEs matter.

### SA-03 Medium: one shared admin bearer both receives and redeems approval tokens; audit rows have no actor
- **Source:** manual. **Location:** `backend/src/support_v2/api/v1/admin.py:79-95` (outbox returns notices including
  the `token` field written at `agent/notifier.py:60`); `api/v1/approvals.py:40-55` (one static bearer);
  `domain/approval_tokens.py:60` and `domain/refund_admin.py:50` (audit records `refund_id` and result only).
- **Exploit scenario:** the "human approval" step is meant to need two things: the admin's channel (the notice) and
  the admin's credential. Anyone holding `P2V2_ADMIN_TOKEN` (a leaked `.env`, shell history, a CI log) can `GET
  /api/v1/admin/outbox` and then `POST /api/v1/approvals/redeem` with each token. That approves every pending refund
  above the cap. The audit log cannot say which person approved, because there is only one shared identity. The
  module docstring states this trade-off (`admin.py:84-85`).
- **Fix:** split the roles. Deliver tokens out of band (real e-mail or an admin inbox with its own login), and drop
  the token from the `/outbox` response, or serve it only to a second credential. Give each approver a named identity
  (per-admin tokens or OIDC). Record `actor` in `approval.redeem`, `approval.reject`, `approval.reissue` and
  `admin.outbox_read`. Consider requiring two approvers above a second threshold.

### SA-04 Medium: insecure-by-default compose posture; the public-deploy guard is opt-in
- **Source:** manual. **Location:** `docker-compose.yml:49` (JWT secret falls back to a value published in the repo),
  `:65` (`P2V2_DEMO_LOGIN` defaults to `1`), `:72` (`P2V2_PUBLIC_DEPLOY` defaults to `0`); `api/v1/sessions.py:46-59`
  (demo login issues a JWT for any `customer_id`, unauthenticated, unaudited); guard at `core/config.py:85-96`.
- **Exploit scenario:** an operator exposes the stack, for example by changing `127.0.0.1:5182` to `5182`, putting a
  tunnel or reverse proxy in front, or deploying the compose file to a VM, without also setting
  `P2V2_PUBLIC_DEPLOY=1`. Anyone can then `POST /api/v1/sessions/demo` for any customer, or forge JWTs with the
  published fallback secret, and read that customer's orders or request their refunds. Ports bound to 127.0.0.1 are
  what keeps this Medium rather than High.
- **Fix:** invert the default. Refuse the published placeholder secret and demo login unless an explicit
  `P2V2_DEV_MODE=1` is set, or refuse them whenever uvicorn binds to anything but loopback. Make compose fail with
  `${P2V2_JWT_SECRET:?set it}` instead of falling back. Audit `session.demo_login`.

### SA-05 Low: Redis without auth and dev Postgres credentials; the public-deploy guard does not check them
- **Source:** manual. **Location:** `docker-compose.yml:27-34` (`redis-server --appendonly yes`, no `requirepass`, host
  port `127.0.0.1:56379`), `:11,:14` (Postgres dev password, host port 55432); `core/config.py:34` (default
  `redis://` URL without credentials); `core/config.py:85-96` checks neither.
- **Exploit scenario:** any local process or container on the compose network can `DEL p2v2:budget_latch:*` or
  `p2v2:authfail:*` (resetting the token-budget latch and the admin brute-force windows), or `SET` a
  `p2v2:session_owner:*` key. The last one does not leak data, because history also filters on `customer_id`
  (`agent/history.py:27`), but it can lock a customer out of their session.
- **Fix:** `--requirepass` (or ACL users) with the password in `.env`, `rediss://` when not local, no host port
  unless needed. Under `P2V2_PUBLIC_DEPLOY=1`, refuse a Redis URL without credentials and the known dev DB password.

### SA-06 Low: app logs are not configured; the WS path id is logged unvalidated (latent log forging)
- **Source:** manual plus probe. **Location:** `channels/ws_chat.py:119` logs the raw path `session_id` when the client
  disconnects; the `SESSION_ID` regex (`:127`) runs only after a valid token. `app.py:55-65` and the `CMD` at
  `backend/Dockerfile:39` set up no logging for `support_v2.*`.
- **Evidence:** the probe confirmed that `%0A` in `/ws/v1/chat/{session_id}` reaches the handler as a real newline.
  With no logging configured, Python's last-resort handler emits only WARNING and above, so the `log.info` at `:119`
  is dropped today. That makes the forgery latent. It also means the INFO security trail (injection flags at
  `agent/graph.py:168`, every tool call at `agent/tools.py:103`) is not emitted in the container. Postgres
  `audit_log` rows remain the record of each action.
- **Exploit scenario:** once INFO logging is switched on (the obvious next step for operations), an unauthenticated
  client can connect to `/ws/v1/chat/x%0A<fake line>` through nginx and disconnect before sending a token. This
  plants fake `auth.failed`, `approval` or `turn` lines that mislead an investigation.
- **Fix:** configure logging explicitly (a JSON formatter that escapes control characters, level INFO for
  `support_v2`). Validate `session_id` with `SESSION_ID.fullmatch` right after `accept()`, close with 4400 on
  mismatch, and log only validated ids.

### SA-07 Medium: pre-auth WebSocket resource exhaustion
- **Source:** manual. **Location:** `channels/ws_chat.py:115` (`accept()` before any check), `:44` (10 s auth wait),
  `:79` (`MAX_FRAME_CHARS` is checked after uvicorn has already received the whole frame; uvicorn 0.56.0's default
  `ws_max_size` is 16 MiB, verified); `frontend/nginx.conf:55-65` (no `limit_conn` or `limit_req`; `client_max_body_size`
  does not apply to WS frames).
- **Exploit scenario:** a script opens thousands of sockets through nginx and sends nothing, or sends 16 MiB frames.
  Each socket holds a coroutine and a buffer for up to 10 s, and the attacker reconnects in a loop. The api runs as a
  single uvicorn process, so legitimate chats stall. After authenticating, one customer can also open many sockets;
  the per-customer RPM bounds turns but not sockets.
- **Fix:** start uvicorn with `--ws-max-size 65536` (bytes; `MAX_FRAME_CHARS` is 16,256 characters, at most 65,024
  UTF-8 bytes; uvicorn 0.56.0 defaults to 16,777,216). In nginx add
  `limit_conn` per address on `/ws/` and `limit_req` on `/api/v1/sessions` and `/api/v1/webhooks`. Cap concurrent
  sockets per customer in Redis. Shorten `AUTH_TIMEOUT_S` to 3 to 5 s.

### SA-08 Low: zero-width characters bypass the injection rules layer
- **Source:** manual plus probe. **Location:** `agent/injection_guard.py:136-138` (`_variants`: NFKC, lower-case and
  de-spacing only; no removal of `Cf`-category characters such as U+200B, U+200C, U+200D, U+2060 or U+FEFF).
- **Exploit scenario:** an override instruction with zero-width joiners inside its keywords passes every rule
  family. In the probe the Wolf layer still flagged it (score 1.0), so today this is a defence-in-depth gap rather
  than a bypass. The masked text still holds the invisible characters when it reaches the model.
- **Fix:** strip `unicodedata.category(ch) == "Cf"` characters (and fold confusables) in `_variants`, and strip them
  from the text sent to the model too. Add a test with zero-width, bidi-override and homoglyph variants of the
  existing core phrases.

### SA-09 Low: injection is judged one message at a time; multi-turn payloads reach the model
- **Source:** manual. **Location:** `agent/graph.py:166-179` (rules and Wolf see only the current `text`), `:244`
  (`messages = [*history, current]`), `agent/history.py:17-53` (last 10 masked messages, including turns that passed
  the guard). Wolf's measured recall is below its own pre-registered bar (`agent/wolf_guard.py:4`).
- **Probe:** in one offline two-message split, Wolf flagged the setup half (1.0) and missed the second (0.016). A setup
  message worded more blandly than that one is the open question. Not measured beyond this one probe.
- **Exploit scenario:** the customer splits an instruction over several harmless-looking messages. Each passes both
  layers alone, and the model reassembles them from history. Impact is bounded by tool least privilege: only the
  customer's own orders, deterministic refund rules, the evidence verifier and fixed refund wording. So the realistic
  harm is off-policy text (misinformation or tone), a wrong slot change or an unwanted refund request on the
  attacker's own account, not a cross-customer leak.
- **Fix:** also score the concatenated recent user turns (history plus current) with the rules and Wolf. Build the
  planned second-stage LLM judge (`docs/v2/eval/redteam_v2_sealed.md:19`) on the model's proposed tool calls before
  they run. Add multi-turn items to the red-team set.

### SA-10 Medium: PII masking before the LLM is incomplete
- **Source:** manual. **Location:** `agent/graph.py:67` (`customer_names` is always empty: "the schema stores none
  yet") and `:159`; v1 `api/src/support_agent/pii.py` covers e-mail, phone, IBAN and names after a salutation only.
- **Exploit scenario (privacy):** "Ich bin Anna Schmidt, Hauptstr. 5, 10115 Berlin, Karte 4111 ..." reaches the LLM
  provider, `messages.content_masked` and the model's context with name, address and card number unmasked. The
  customer is the source, but the system promises masked storage. For real data that is a GDPR data-minimisation
  issue and possibly PCI scope.
- **Fix:** populate `customer_names` from the signed-in customer's record. Add patterns for PAN (with Luhn check),
  postal address and postcode, and dates of birth. Consider a NER pass (local model) with tests for each class.

### SA-11 Low: unkeyed, truncated phone hashes used as identifiers
- **Source:** manual. **Location:** `channels/whatsapp_webhook.py:63` (`session_id = "wa-" + sha256(phone:day)[:20]`),
  `channels/retry_worker.py:144` (`sender_hash = sha256(phone)[:20]`).
- **Exploit scenario:** whoever can read `messages`, `audit_log`, Redis keys, Langfuse sessions or dead webhook rows
  can recover the phone number by trying candidates offline. Phone space is small (about 10^9 to 10^11 per country
  prefix), and `day` is known. `core/auth_throttle.py:87-96` uses a keyed HMAC for exactly this reason.
- **Fix:** use `hmac(server_key, ...)`, with a key derived like `fingerprint_key_from`, for both ids.

### SA-12 Low: raw phone and message text kept in `webhook_events` until processed
- **Source:** manual. **Location:** `channels/whatsapp_webhook.py:106` (payload stored with `from` and `text`); only
  `processed` (`retry_worker.py:148`) and `dead` (`:137`) rows are redacted. `received`, `processing` and `failed`
  rows keep raw PII through up to 5 attempts plus 300 s leases.
- **Exploit scenario:** a DB read (backup, replica, support query) during an outage, when rows pile up as `failed`,
  exposes raw phone numbers and unmasked text.
- **Fix:** store the text masked and the sender as an HMAC plus an encrypted copy (or look up `customer_id` at
  receipt and store that instead of the phone). Set a max age that buries unprocessed rows.

### SA-13 Low: missing security headers, and no tests for nginx rules
- **Source:** manual. **Location:** `frontend/security-headers.conf:2-4` (CSP, nosniff and Referrer-Policy only).
- **Evidence:** no `Strict-Transport-Security` (TLS ends outside nginx, but the header should be set at whatever
  terminates TLS), no `X-Frame-Options` (CSP `frame-ancestors 'none'` covers modern browsers), no
  `Permissions-Policy` or `Cross-Origin-Opener-Policy`. No test asserts the headers or the admin-path 404 at
  `frontend/nginx.conf:51`. The regex location does take precedence over the `/api/` prefix in nginx's matching
  order, so the 404 works today, but nothing guards it against a refactor.
- **Exploit scenario:** once served over HTTPS without HSTS, a user on hostile Wi-Fi who types the bare host is
  SSL-stripped on the first request. Old browsers that ignore `frame-ancestors` can frame the chat for clickjacking.
  A refactor that drops the regex location silently exposes `/api/v1/admin/outbox` and its live tokens through
  nginx, guarded only by the bearer.
- **Fix:** add `X-Frame-Options DENY`, `Permissions-Policy` (camera, microphone, geolocation off) and
  `Cross-Origin-Opener-Policy same-origin`, plus HSTS at the TLS terminator (document it in "Before any public host").
  Add a test that parses `nginx.conf` and `security-headers.conf`, or a compose smoke test with curl, covering the
  headers and the 404s.

### SA-14 Low: nginx forwards any `Upgrade` value on `/ws/` (h2c smuggling pattern)
- **Source:** semgrep `possible-nginx-h2c-smuggling`. **Location:** `frontend/nginx.conf:58`.
- **Exploit scenario:** a client sends `Upgrade: h2c` to `/ws/...`. If the backend ever accepted h2c, the tunnel would
  bypass nginx's per-path rules, including the admin 404. uvicorn does not implement h2c today, so this is not
  exploitable now. It is kept as hardening because the admin 404 is a control that depends on nginx.
- **Fix:** map the header so only `websocket` is forwarded, for example `map $http_upgrade $ws_upgrade { websocket
  websocket; default ""; }`, and use `$ws_upgrade`.

### SA-15 Low: no JWT revocation; a refresh does not retire the old token
- **Source:** manual. **Location:** `core/jwt_auth.py:60-74` (stateless verify, no `jti` or deny-list, no `aud`);
  `api/v1/sessions.py:77-110`.
- **Exploit scenario:** a stolen token stays valid until its `exp` (up to 1 h) even after the user refreshes, and the
  thief can keep refreshing up to the 24 h `auth_time` limit. The server cannot log a session out.
- **Fix:** add `jti` and store the current `jti` per `sid` in Redis, so a refresh rotates it and verify checks it. Add
  a logout endpoint that deletes it. Add `aud`.

### SA-16 Info: FastAPI docs and OpenAPI schema enabled on the api port
- **Source:** manual plus probe. **Location:** `app.py:59` (`FastAPI(title=...)` with default `docs_url`,
  `redoc_url`, `openapi_url`). nginx does not proxy `/docs`, and 8022 is bound to loopback.
- **Exploit scenario:** if 8022 is ever exposed, the schema hands an attacker the full admin and webhook surface
  (paths, bodies, the `/simulate` route) for free. Reconnaissance only; every route still enforces its own auth.
- **Fix:** `FastAPI(docs_url=None, redoc_url=None, openapi_url=None)` when `public_deploy` is set.

### SA-17 Low: base images tag-pinned only; CI has no security scanning
- **Source:** manual. **Location:** `backend/Dockerfile:3`, `frontend/Dockerfile:2,9`, `docker-compose.yml:7,27`
  (postgres and redis tags); `.github/workflows/ci-v2.yml` has lint, type, test and build steps but no bandit,
  pip-audit, npm audit, gitleaks or trivy. `actions/checkout` keeps the default `persist-credentials: true` (`:41`).
  The same applies to `.github/workflows/e2e-v2.yml:56`, which appeared during the audit. That workflow is otherwise
  sound: `pull_request` (not `pull_request_target`), `contents: read`, SHA-pinned actions, no secrets, gitleaks 0.
  Its failure artifacts (Playwright traces, api log; `:104-125`) can hold CI-only session JWTs for synthetic data,
  which is acceptable at a 14-day retention.
- **Exploit scenario:** SA-01 and SA-02 arise because a tag froze on an old layer locally and nothing alerted. A
  compromised or moved tag would also be picked up silently.
- **Fix:** digest-pin every image. Add a CI job running `pip-audit`, `npm audit --omit=dev`, gitleaks and trivy on the
  built images (fail on fixable HIGH and above). Set `persist-credentials: false`.

### SA-18 Info: the api image keeps the uv build cache under `/root/.cache/uv`
- **Source:** trivy (secret-scan paths). **Location:** `backend/Dockerfile:16` (`uv sync` as root without
  `--no-cache` or a cache mount).
- **Exploit scenario:** none directly. The cache is a second, root-owned copy of every wheel. It doubles what a
  scanner must triage (FP-09 appears twice because of it) and adds 353 MB (measured) to the image.
- **Fix:** `RUN --mount=type=cache,target=/root/.cache/uv uv sync ...`, or a multi-stage build (see SA-02).

### SA-19 Low: standard refunds are recorded by a model tool call with no confirmation step
- **Source:** manual. **Location:** `domain/refund_service.py:92` (standard refunds go straight to `approved`),
  `agent/tools.py:167`; the only guard on intent is the prompt (`agent/prompts/chat_system.md`, rule 4).
- **Exploit scenario:** a hallucinating or steered model calls `request_refund` when the customer only asked a
  question, and an EUR 50-or-less refund is recorded as approved. Mitigations: own orders only, deterministic rules,
  one active refund per order, ledger only (no money moves), and fixed reply wording. The project rule "anything
  risky needs a human-approval step" is met only for the pending path.
- **Fix:** add a two-step flow: the tool returns a quote, and the customer confirms in the next turn with a
  server-side nonce before the ledger row is written. Or mark auto-approved rows for a daily human review.

### SA-20 Low: demo-mode cost and abuse surface (`/simulate`, unlimited sessions)
- **Source:** manual. **Location:** `channels/whatsapp_webhook.py:208` (`text` has no `max_length`; the 4,000-character
  cap runs later), `:211-222` (unauthenticated when `demo_login` is on, runs a full turn synchronously);
  `api/v1/sessions.py:57` (a fresh session, and so a fresh 30,000-token budget, per login).
- **Exploit scenario:** with `P2V2_LLM_MODE=live` and demo login on, a script spreads turns across all synthetic
  customers and new sessions. The per-customer RPM (20) and the global spend cap (`agent/llm.py:153`) bound the
  money, but the cap is reached quickly and chat then stops for everyone (denial of wallet, then denial of service).
- **Fix:** refuse `llm_mode=live` together with `demo_login` unless explicitly allowed. Add `max_length=4000` to
  `SimulatedMessage.text`. Add a per-address limit on `/sessions/demo` and `/simulate` (nginx `limit_req`).

### SA-21 Low: anyone who reaches 8022 can lock the real admin out
- **Source:** manual. **Location:** `core/auth_throttle.py:52-53` (10 per address and credential, 50 global per 10 min);
  the trade-off is documented at `:7-10`.
- **Exploit scenario:** 50 bad bearers every 10 minutes from any local process keep `/approvals` and `/admin` at 429.
  Pending refunds then expire their 15-minute tokens unapproved.
- **Fix:** exempt a valid bearer from the global window (check the bearer first, in constant time, then apply the
  windows only to failures), or key the global window on unverified credentials only. Alert on `auth.throttled`.

### SA-22 Info: the embedder download is not revision-pinned (eval-only path)
- **Source:** bandit B615 context review. **Location:** `cache/embedder.py:33-55` (`TextEmbedding(model_name=...)`
  without revision or sha256). `FastEmbedder` is not constructed by the running app (`app.py` wires `WolfGuard`
  only); it is used by evaluation code.
- **Exploit scenario:** if the embedder is wired back into the app, a compromised or force-pushed Hugging Face repo
  would load a different model with no integrity check. Eval results could also shift silently between runs.
- **Fix:** pin a revision and sha256 like `agent/wolf_guard.py` before wiring it into the app again.

### SA-23 Low: a frozen business date is allowed in a public deploy
- **Source:** manual. **Location:** `docker-compose.yml:50` (`P2V2_REFERENCE_DATE` defaults to `2026-12-01`);
  `core/config.py:37`; the 14-day window uses it (`domain/refund_rules.py:41`, via `channels/turns.py` business clock).
- **Exploit scenario:** on a real deployment with the default left in place, "today" never advances. An order
  delivered within 14 days of the frozen date stays auto-refundable forever, and newer orders look "delivered in the
  future" and go to a human.
- **Fix:** under `P2V2_PUBLIC_DEPLOY=1`, refuse a set `P2V2_REFERENCE_DATE`; drop the compose default.

## False positives

| ID | Tool / rule | Location | Hits | Why it is not a vulnerability |
|---|---|---|---|---|
| FP-01 | bandit B105 hardcoded password | `benchmarks/redteam_live.py:61,62` | 2 | Throwaway values for an in-process app the red-team harness builds itself (`:280-281`); marked `noqa`, never production config |
| FP-02 | bandit B105 | `cache/embedder.py:28`, `datasets/paths.py:30` | 2 | The string `"1"` is an env flag (`HF_HUB_DISABLE_IMPLICIT_TOKEN`), not a password |
| FP-03 | bandit B101 assert | `benchmarks/redteam_live.py:288`, `guard_eval/v2run.py:148`, `intent_eval/oos.py:33` | 3 | Offline evaluation scripts, not request paths |
| FP-04 | bandit B311 random | `guard_eval/emails.py:467`, `guard_eval/embedded.py:54`, `guard_eval/run.py:353` | 3 | Seeded shuffles for reproducible eval data; every security token uses `secrets` (`approval_tokens.py:44`, `sessions.py:57`) |
| FP-05 | bandit B615 HF download without revision | `datasets/fetch.py:169`, `guard_eval/v3model.py:51`, `backend/scripts/fetch_wolf_guard.py:54` | 3 | `revision=` is passed as a variable and checked (`v3model.py:42-43` refuses a differing sha; fetch verifies LFS sha256) |
| FP-06 | semgrep avoid-sqlalchemy-text | `domain/tx.py:47,48` | 2 | `SET LOCAL` with module integer constants; no user input |
| FP-07 | semgrep request-host-used | `frontend/nginx.conf:43,60` | 2 | `Host` is forwarded to the app's own api, which has no host-based routing, redirects or URL building |
| FP-08 | gitleaks | whole-repo `dir` scan | 82 | All in gitignored third-party or build trees (`.venv`, `ui/.next`, `.claude/worktrees`); none in v2 files; history and every v2 path: 0. Not counted in the FP total |
| FP-09 | trivy secret `gcp-service-account` | `anthropic` SDK files in `/repo/backend/.venv/.../anthropic/{resources,types}/beta/*` and the same files in `/root/.cache/uv` | 20 | The match is a documentation example path in the SDK's docstrings, not a key |

FP total counted above: 13 (bandit) + 4 (semgrep) + 20 (trivy) = 37. FP-08 is reported for completeness but sits
outside the audited scope and is not counted.

## Checklist: OWASP Top 10 (2021)

| Category | Status | Evidence |
|---|---|---|
| A01 Broken Access Control | Pass with gaps | Ownership in SQL `agent/tools.py:116`, `domain/refund_service.py:81`, `domain/booking_service.py:53`; WS `sid` binding `channels/ws_chat.py:127` and owner `:54`; admin routers `api/v1/admin.py:25`, `metrics.py:18`; nginx 404 `frontend/nginx.conf:51`; no CORS middleware (same-origin only, `app.py:59-65`). Gaps: SA-03, SA-04 |
| A02 Cryptographic Failures | Pass with gaps | HS256 with a 32-byte minimum `core/jwt_auth.py:11,63`, `core/config.py:75`; tokens from `secrets` `domain/approval_tokens.py:44`, SHA-256 at rest `:32`; HMAC webhook `channels/whatsapp_webhook.py:53`; keyed fingerprints `core/auth_throttle.py:87`. Gaps: SA-11 (unkeyed phone hash); no TLS inside compose (loopback only) | <!-- pragma: allowlist secret -->
| A03 Injection | Pass | SQLAlchemy Core everywhere; `text()` only with constants or bind params (`api/v1/metrics.py:24`, `domain/tx.py:47`); React renders text; no `shell=True`, `eval`, `pickle` or `yaml.load` (grep). Log injection: SA-06 |
| A04 Insecure Design | Gaps | Strong: fail-closed Redis (`core/redis_guard.py:20`), evidence verifier, idempotent ledger. Gaps: SA-03, SA-09, SA-19, SA-23 |
| A05 Security Misconfiguration | Gaps | SA-04, SA-05, SA-13, SA-14, SA-16; good: non-root api `backend/Dockerfile:27`, loopback ports `docker-compose.yml:14,34,81,120`, `server_tokens off` `frontend/nginx.conf:17` |
| A06 Vulnerable and Outdated Components | **Fail** | pip-audit 0, npm audit 0, but images: SA-01 (critical, fixable), SA-02; SA-17 |
| A07 Identification and Authentication Failures | Pass with gaps | Required claims, alg pinned, `auth_time` 24 h cap `core/jwt_auth.py:14-15,63`; throttle on admin and refresh. Gaps: SA-15, SA-21, demo login SA-04 |
| A08 Software and Data Integrity Failures | Pass with gaps | `uv.lock --frozen` `backend/Dockerfile:16`; `npm ci` `frontend/Dockerfile:5`; CI actions SHA-pinned `ci-v2.yml:41`; Wolf files sha256-pinned `agent/wolf_guard.py:36,61`; webhook HMAC. Gaps: SA-17 (image digests), SA-22 |
| A09 Security Logging and Monitoring Failures | Pass with gaps | Audit rows for turns, refunds, approvals, auth failures (`channels/turns.py:116`, `domain/approval_tokens.py:60`, `core/auth_throttle.py:162`); token redaction `core/log_redaction.py:14`; exception types only, never messages (`agent/llm.py:178`). Gaps: SA-06 (no logging configured, so INFO security logs are dropped; latent log forging), no actor in SA-03, demo login unaudited (SA-04), no alerting |
| A10 Server-Side Request Forgery | N/A, pass | No user-controlled URL is fetched; outbound hosts come from settings only (`agent/llm.py:122`, `core/tracing.py:44-48`) |

## Checklist: OWASP Top 10 for LLM Applications (2025)

| Category | Status | Evidence |
|---|---|---|
| LLM01:2025 Prompt Injection | Partial | Rules `agent/injection_guard.py:121` OR'd with Wolf `agent/wolf_guard.py` (wired `agent/graph.py:175`), fail closed `graph.py:193`, flagged text withheld from history `agent/turn.py:133`; prompt treats input as data `prompts/chat_system.md:17`. Gaps: SA-08, SA-09; the second-stage judge is planned only (`docs/v2/eval/redteam_v2_sealed.md:19`) |
| LLM02:2025 Sensitive Information Disclosure | Partial | PII mask before the model `graph.py:159` and before streaming `:393`; tools never return e-mail, phone or token (`agent/tools.py` docstring, `test_idor_prevention.py:116,156`); raw input never stored `agent/turn.py:131`. Gaps: SA-10, SA-11, SA-12 |
| LLM03:2025 Supply Chain | Pass with gaps | Wolf revision and sha256 pinned, start-up refuses a changed file (`wolf_guard.py:32,36,61`, `app.py:82`); fetch without HF token (`backend/scripts/fetch_wolf_guard.py`); lockfiles. Gaps: SA-17, SA-22 |
| LLM04:2025 Data and Model Poisoning | Pass | No online learning; guard weights hash-checked (`agent/learned_guard.py:31,135`); the policy cache stores FAQ ids, never free text (`cache/redis_policy_cache.py:74-95`) |
| LLM05:2025 Improper Output Handling | Pass | Evidence verifier `graph.py:375`; refund text by code `:387`; tool args validated strictly `agent/tool_schemas.py:65-80`; UI renders text only (no `dangerouslySetInnerHTML` in `frontend/src`) |
| LLM06:2025 Excessive Agency | Pass with gaps | Five narrow tools, no identity parameter, 4 calls per turn (`graph.py:55`), human approval above the cap (`domain/refund_service.py:92-96`). Gaps: SA-19, SA-03 |
| LLM07:2025 System Prompt Leakage | Pass | The system prompt holds no secrets or authorisation logic (`agent/prompts/chat_system.md`); authorisation lives in code |
| LLM08:2025 Vector and Embedding Weaknesses | N/A | No semantic tier or vector store at runtime (`cache/redis_policy_cache.py:7`); exact cache keyed by `sha256(lang, normalised masked text)` `:74-76` |
| LLM09:2025 Misinformation | Pass with gaps | Every number, date and amount must come from this turn's tool data (`agent/evidence_verifier.py:94`), otherwise hand-off; FAQ answers are verified quotes. Residual: free text outside facts (SA-09) |
| LLM10:2025 Unbounded Consumption | Pass with gaps | Input cap `core/limits.py:7`; RPM `graph.py:203`; atomic token budget with latch `core/budget_breaker.py`; spend cap before each call `agent/llm.py:153`; 800 max output tokens `:42`; turn deadline. Gaps: SA-07, SA-20 |
