# End-to-end tests (Playwright, Chromium)

They drive the real UI against a running stack (offline model, USD 0, no key). Nothing here starts the stack.

```bash
# 1. the stack: a local demo (P2V2_DEMO=1 on 127.0.0.1), an approver key and the approver ids (SA-03)
P2V2_LLM_MODE=offline P2V2_DEMO=1 P2V2_LISTEN_HOST=127.0.0.1 P2V2_DEMO_LOGIN=1 P2V2_REFERENCE_DATE=2026-12-01 P2V2_RPM_LIMIT=1000 P2V2_DEMO_RPM_PER_ADDRESS=120   P2V2_APPROVER_SIGNING_KEY=<throwaway, 32+ bytes> P2V2_APPROVER_IDS=e2e-approver   docker compose -f docker-compose.yml up -d --build
# 2. an approver token for the tests (same key)
export E2E_APPROVER_TOKEN=$(P2V2_APPROVER_SIGNING_KEY=<the same key>   uv run --project backend python -m support_v2.core.approver_auth issue e2e-approver)
# 3. the tests (Playwright starts the approver page, `npm run admin`, on 127.0.0.1:5183)
cd frontend && npm ci && npx playwright install chromium
npm run e2e
# 4. README screenshots (docs/v2/screenshots/*.png)
npm run e2e:screenshots
docker compose -f docker-compose.yml down   # no -v
```

Variables: `E2E_BASE_URL` (default http://127.0.0.1:5182), `E2E_API_URL` (default http://127.0.0.1:8022),
`E2E_ADMIN_URL` (the approver page; default http://127.0.0.1:5183, started by Playwright), `E2E_APPROVER_TOKEN`
(else the file `data/e2e/approver_token` that `ci/serve_api.py` writes), and `E2E_OUTBOX_DIR` / `E2E_MAILBOX_DIR`
(the api's approval outbox and the approver's mailbox as host folders; the mailbox defaults to `<outbox>/mailbox`;
without them the approval code is read from the compose `api` container). The outbox holds only the code's SHA-256;
the plaintext code is in the mailbox, which no endpoint serves.

The refund test uses up one order per run (one refund per order). On a database that was not reset it steps over
orders that already have a refund; when none is left, reset with `docker compose down -v`.
CI: `.github/workflows/e2e-v2.yml` (it uses `ci/serve_api.py`: the learned guard in replay mode, which refuses any
text without a recorded score; record new e2e texts with `backend/scripts/record_wolf_replay.py`).

Accessibility: `e2e/a11y.e2e.ts` runs axe (`@axe-core/playwright`, WCAG 2.x A/AA tags, no rule disabled) on each
screen and its main states at 375 px and 1440 px, and checks sideways scroll, the focus ring and the tab order. It mocks the
empty, broken and approver-list states with `page.route`, so it uses up no refund order.
