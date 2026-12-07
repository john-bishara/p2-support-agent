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
