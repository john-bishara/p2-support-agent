# Decisions (v2)

## DB/Redis tests fail instead of skipping
A skipped test looks green. If Postgres or Redis is down, fixtures call `pytest.fail` with the
"start it: docker compose -f docker-compose.yml up -d postgres redis" hint, so a missing service is never hidden.

## `api` compose service sits behind the `app` profile
The FastAPI app does not exist until Task 10, so `up` must not try to start it. Task 10 removes the profile.

## Docker build context is the repo root
`backend` depends on v1 (`../api`) as a path dependency, so the image build needs `api/` in its context.
The Dockerfile uses `backend/Dockerfile` with context `.`.

## Dev-only JWT fallback in compose
`P2V2_JWT_SECRET` defaults to `dev-only-change-me` in `docker-compose.yml` so `up postgres redis` works without `.env`.
Settings itself has no default for the secret. Never use the fallback outside this machine.

## Schema, migration and seed (Task 2)
- Extra tables beyond the blueprint: `audit_log` (every automated action) and `webhook_events` (WhatsApp/Telegram dedupe, unique per `(channel, external_id)`) are needed by later tasks.
- Tests build the schema with `alembic upgrade head` once per session and TRUNCATE ... RESTART IDENTITY CASCADE before each test; the schema test runs downgrade base then upgrade head on the test DB. Alembic runs in a worker thread because its async env.py starts its own event loop.
- `alembic/env.py` takes the URL from `sqlalchemy.url` if set programmatically, else `P2V2_DATABASE_URL`, else it fails with a clear error (no silent default). Nothing secret lives in `alembic.ini`.
- Seed uses `INSERT ... ON CONFLICT DO NOTHING RETURNING id`, so the report counts only newly inserted rows (a second run reports 0). Slots are idempotent on their natural key: `starts_at` is UNIQUE and the seed inserts without ids, so the id sequence stays correct. Slot times are UTC.
- The fixture has one order per customer email (60 customers, 60 orders); the tests compute the customer count from the fixture instead of hard-coding it. Customer phone and B2B tier come from the first order seen for that email.
- ruff: `alembic` is declared third-party in isort config because `backend/alembic/` would otherwise look first-party.

## Refunds, booking and approval tokens (Task 3 + Task 4 domain)
- **Row locks, not app-level checks.** `reschedule_delivery_slot` and `request_refund` read the rows they decide on with
  `SELECT ... FOR UPDATE` inside one transaction, so "is the slot free?" and "book it" cannot interleave. Fixed lock order:
  order row -> target slot -> the order's previous slot(s) by id. A previous slot is only locked after the target is won,
  so no two transactions can wait on each other in a cycle.
- **Ownership in the WHERE clause.** The order is fetched with `id = :order AND customer_id = :customer`; missing and
  foreign orders both return `not_found` and a foreign caller never locks someone else's row.
- **Refund idempotency.** The order row lock serialises concurrent requests for one order, so a duplicate sees the
  committed ledger row and gets it back with `approval_token=None`. `INSERT ... ON CONFLICT DO NOTHING` on the unique
  `(order_id, idempotency_key)` is only a backstop (no IntegrityError mid-transaction, no savepoint needed); the
  concurrency test exercises the lock path, not the ON CONFLICT path.
- **Full amount only.** A refund request is always for the order's full `amount_cents`; partial refunds are out of scope.
  A ledger row is a record of the decision; no money moves. Only status `delivered` with a date qualifies.
- **Token clock.** `request_refund` takes `today` (rules) and an optional keyword `now` (UTC, defaults to the wall clock)
  for the token expiry. A token is expired at exactly `issued + 15 min`. Redeeming a token whose refund is no longer
  `pending_approval` (e.g. rejected) spends the token and returns `used`; it never re-approves. `issue_token` is async
  (it flushes) and joins the caller's transaction.
- **DB timeouts and retries.** Every domain transaction runs through `domain/tx.run_in_transaction`: `SET LOCAL
  lock_timeout = 10s` and `statement_timeout = 20s` (10 s is margin: a 5 s timeout tripped once, while another
  pytest run was TRUNCATE-ing the then-shared test DB with slow fsync on Docker Desktop; 5 s was not re-tested after
  test isolation); deadlock / lock timeout / serialization failure
  (SQLSTATE 40P01 / 55P03 / 40001) are retried up to 3 times with 50/100 ms backoff (safe: the failed transaction rolled back), then `DatabaseBusyError`.
- **Test pool.** The test engine uses `pool_size=10, max_overflow=10, pool_timeout=10`, explicitly sized for the
  10-session concurrency tests (one AsyncSession per coroutine).

## Test runs are isolated from each other (database per run, Redis key prefix)
Two pytest runs at once (Stop hook + reviewer) shared `p2v2_test` and Redis DB 15, so one run's TRUNCATE/FLUSHDB
wiped the other's rows mid-test. Now each run creates `p2v2_test_<epoch>_<pid>_<rand6>` (via the `postgres`
maintenance DB, AUTOCOMMIT), migrates it, and drops it WITH (FORCE) at the end; run DBs older than 1 h are dropped
best effort (age read from the epoch in the name, so no superuser file access is needed). The `p2v2` role is the
image's POSTGRES_USER (superuser), so it can CREATE DATABASE without an extra grant. Redis: no FLUSHDB; each run
gets a `redis_prefix` fixture (`p2v2test:<run id>:`) and deletes only its own keys (SCAN + DEL). Redis code in later
tasks must take a key prefix/namespace argument so tests can pass `redis_prefix`.

## One active refund per order (Task 3 review)
Controller ruling: an order has at most one refund that is `approved` or `pending_approval`. A request with a
different idempotency key gets the existing row back (`approval_token=None`, reason "refund already exists for
order"); a new refund is possible only after the old one is `rejected`. Enforced twice: in code (under the order row
lock, after the key lookup misses) and in the DB by the partial unique index
`uq_refund_one_active_per_order ON refund_ledger(order_id) WHERE status <> 'rejected'` (migration 0002). The insert
uses `ON CONFLICT DO NOTHING` without a target so either unique backstop yields "re-read the row"; if no conflicting
row is visible, `RefundInvariantError` is raised instead of guessing.

## Cross-service lock order
Every path takes row locks in this order: order -> delivery slot(s) by id; order -> refund ledger -> approval token
(request_refund); approval token -> refund ledger (redeem_token: token row FOR UPDATE, then the conditional ledger
UPDATE). Any future reject/cancel path must lock the token row before the ledger row, or it can deadlock with a
concurrent redeem.

## Retries and lost connections
Only deadlock, lock timeout and serialization failure are retried: Postgres guarantees those transactions rolled back.
A lost connection raises `OutcomeUnknownError` and is never retried automatically, because the COMMIT may already have
happened; the caller must re-read the state first.

## Audit log lines after commit
Audit rows are written in the action's transaction. The matching log line is emitted from the session's
`after_commit` event (and discarded on rollback), so logs never report an action that was rolled back.

## Fast test cleanup
`clean_db` deletes rows table by table in reverse FK order and resets sequences with `setval`, instead of TRUNCATE
(which rewrote and fsynced every table file: seconds per test on Docker Desktop). Each run's database also has
`synchronous_commit = off`; that is safe only because test data is throwaway. The full suite went from 247 s
(165 s on a quiet machine) to 15 s.

## Approvals API fails closed and validates the token shape first
The approvals endpoints answer 503 when `P2V2_ADMIN_TOKEN` is unset (never "open by default"); the bearer is compared
with `hmac.compare_digest`. The path token must match 43 urlsafe-base64 characters or the request is a 404 before any DB
call, so junk cannot reach Postgres. Tokens are never logged or echoed. `OutcomeUnknownError` maps to 503 "check the
refund state before retrying" (the commit may have happened); `DatabaseBusyError` maps to a retryable 503.

### Approvals API: known gaps
The token sits in the URL path, so uvicorn's access log would record it; Task 10 adds a redacting filter on
`uvicorn.access`. There is no brute-force throttle on the admin bearer yet: it is a long random value, and the Task 10
limiter may cover this router.
