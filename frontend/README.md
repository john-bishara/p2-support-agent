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

**Live mode costs real money.** With `P2V2_LLM_MODE=live` and `ANTHROPIC_API_KEY` set, every message the agent
answers with the model is a paid Claude call. Spend is capped by `P2V2_SPEND_CAP_USD` (default $1). The meter is kept
in the `live_spend` volume, so recreating the api container does not reset it; `docker compose down -v` does. Use live
mode only with John's OK. The inspector's cost meter then reads "real Claude API spend", and each answer is labelled
with its source (Claude, offline template, knowledge base or cache).

nginx serves the build and proxies `/api` and `/ws` (with the WebSocket upgrade headers) to the `api` service. It
re-resolves `api` every 10 s, so recreating the api container needs no frontend restart. Tokens in URLs stay out of
nginx's logs:
- The access log records the path only, never the query string, so the chat token (`/ws/...?token=`) is not logged.
  Approval-token paths (`/api/v1/approvals/<token>`) have no access log at all.
- nginx's error log always writes the full request line, so `/ws/` and `/api/v1/approvals/` log errors at `crit`
  only. An unreachable api is therefore NOT logged for those two paths; see the api's own logs (which redact tokens).

## Develop

```bash
cd frontend
npm ci
npm run dev        # http://127.0.0.1:5182, proxies to the api on 127.0.0.1:8022 (P2V2_API_URL overrides)
npm test           # Vitest + Testing Library
npm run lint       # ESLint flat config (bans dangerouslySetInnerHTML / innerHTML)
npm run typecheck
npm run build
```

## How it handles data

- Server text is rendered as text only. The user's own message is shown only after the server's input guard reports no
  personal data. If the guard masked something, the bubble shows the masked kinds and counts instead. If the turn
  was refused before the guard ran, the text is not shown.
- The session JWT lives in memory and in the WebSocket URL (`?token=`, which the server requires). It is never stored.
- Close codes 4401 (bad or expired token) and 4403 (token for another session) stop the client and show a message.
  Other drops reconnect with exponential backoff.
- The inspector shows the web chat only; simulated WhatsApp turns show their stored reply and status in their own tab.
