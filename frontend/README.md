# Support agent inspector (v2 frontend)

A split-screen React + TypeScript page for the v2 support agent. On the left, a customer chats through the web socket or
the WhatsApp simulator. On the right, the inspector shows what the agent did on each turn: guardrail events, PII
masking counts, cache hits, tool calls, running USD cost and the refund approval queue. Customers and orders are
synthetic, and the WhatsApp channel is simulated (nothing is sent).

## Run with the v2 stack (port 5182)

```bash
# Both values on the command line override .env:
# - P2V2_LLM_MODE=offline: answers come from templates, the knowledge base and the cache; no model call, cost $0.
# - P2V2_DEMO_LOGIN=1: a .env copied from .env.example sets 0, and then the customer list answers 404.
P2V2_LLM_MODE=offline P2V2_DEMO_LOGIN=1 docker compose -f docker-compose.yml up -d --build
# open http://127.0.0.1:5182
```

The command above is bash (Git Bash). In PowerShell, set the two values first:

```powershell
$env:P2V2_LLM_MODE = "offline"; $env:P2V2_DEMO_LOGIN = "1"
docker compose -f docker-compose.yml up -d --build
```

**Live mode costs real money.** With `P2V2_LLM_MODE=live` and `ANTHROPIC_API_KEY` set, every message the agent
answers with the model is a paid Claude call. Spend is capped by `P2V2_SPEND_CAP_USD` (default $1). The meter and
the cumulative spend ledger live in the repo's `data/spend/` (bind-mounted), so neither recreating the api container
nor `docker compose down -v` resets them. Use live mode only with John's OK. The inspector's cost meter then reads "real Claude API spend", and each answer is labelled
with its source (Claude, offline template, knowledge base or cache).

nginx serves the build and proxies `/api` and `/ws` (with the WebSocket upgrade headers) to the `api` service. It
re-resolves `api` every 10 s, so recreating the api container needs no frontend restart.
- No token travels in a URL any more: the chat token is the WebSocket's first frame, and an approval token is
  redeemed in a POST body. Both nginx logs therefore keep their normal levels (the access log still records `$uri`
  only, never the query string).
- The admin surfaces (`/api/v1/approvals`, `/api/v1/admin`, `/api/v1/metrics`) answer 404 on this port: they are
  used on the api port 8022 only, with the admin bearer.

## Develop

```bash
cd frontend
npm ci
npm run dev        # http://127.0.0.1:5182, proxies to the api on 127.0.0.1:8022 (P2V2_API_URL overrides)
npm test           # Vitest + Testing Library
npm run lint       # ESLint flat config (bans dangerouslySetInnerHTML / innerHTML)
npm run typecheck
npm run build
npm run e2e        # Playwright against a running stack, incl. axe checks (e2e/README.md)
```

## Look and accessibility

The chat side and the approver page share one style: tokens, type roles and wireframes are in
`docs/v2/UI-POLISH.md`. Every screen has loading, empty and error states, the layout works from 375 px up, and
`e2e/a11y.e2e.ts` runs axe (WCAG 2.x A/AA) on the screens at 375 and 1440 px. Screenshots are in
`docs/v2/screenshots/` (`npm run e2e:screenshots`).

## How it handles data

- Server text is rendered as text only. The user's own message is shown only after the server's input guard reports no
  personal data. If the guard masked something, the bubble shows the masked kinds and counts instead. If the turn
  was refused before the guard ran, the text is not shown.
- The session JWT lives in memory only, never in storage or a URL. After the WebSocket opens, the client sends
  `{"token": ...}` as its first frame; the server answers `ready` (with the token's `expires_at`) and only then may
  messages be sent. No first frame within 10 s closes the socket with 4401.
- The token is refreshed at 80% of its life (`POST /api/v1/sessions/refresh`, bearer = the current token) and handed
  to the open socket as a new `{"token": ...}` frame. A session lasts at most 24 h from login; then the user logs in
  again. At the token's expiry the server closes the socket with 4401.
- Close codes 4401 (bad, missing or expired token) and 4403 (token for another session or customer) stop the client
  and show a message. Other drops reconnect with exponential backoff.
- The inspector shows the web chat only; simulated WhatsApp turns show their stored reply and status in their own tab.
