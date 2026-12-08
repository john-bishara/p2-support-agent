# End-to-end tests (Playwright, Chromium)

They drive the real UI against a running stack (offline model, USD 0, no key). Nothing here starts the stack.

```bash
# 1. the stack (the api needs P2V2_ADMIN_TOKEN for the approval test; any 32+ byte throwaway value)
P2V2_LLM_MODE=offline P2V2_DEMO_LOGIN=1 P2V2_RPM_LIMIT=1000 P2V2_ADMIN_TOKEN=<throwaway> \
  docker compose -f docker-compose.yml up -d --build
# 2. the tests
cd frontend && npm ci && npx playwright install chromium
E2E_ADMIN_TOKEN=<the same value> npm run e2e
# 3. README screenshots (docs/v2/screenshots/*.png)
E2E_ADMIN_TOKEN=<the same value> npm run e2e:screenshots
docker compose -f docker-compose.yml down   # no -v
```

Variables: `E2E_BASE_URL` (default http://127.0.0.1:5182), `E2E_API_URL` (default http://127.0.0.1:8022),
`E2E_ADMIN_TOKEN`, and `E2E_OUTBOX_DIR` (the api's approval outbox as a host folder; without it the approval token is
read from the compose `api` container).

The refund test uses up one order per run (one refund per order). On a database that was not reset it steps over
orders that already have a refund; when none is left, reset with `docker compose down -v`.
CI: `.github/workflows/e2e-v2.yml` (it uses `ci/serve_api.py` for a replayed/fake learned guard).
