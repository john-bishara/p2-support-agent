# Deploying the public demo

There are two public demos. The static in-browser demo on GitHub Pages is free and needs no server; the
server demo below needs a host and a domain.

## In-browser demo on GitHub Pages (free, static)

**Status: not deployed yet.** It goes live at https://john-bishara.github.io/p2-support-agent/ once Pages is
switched on. The page is `site/`, built by `scripts/build_site.py` into `_site/`. It runs the project's own check
modules in the visitor's browser through Pyodide and replays the recorded drafts; it has no server, no API key and
no analytics. `.github/workflows/pages.yml` builds it and runs its tests on every push to `main` (and on
**Actions → pages → Run workflow**). Its deploy job is skipped until the repository variable `PAGES_ENABLED` is
`true`, so `main` stays green before Pages exists.

**The owner's steps (two settings, both in the repository on GitHub):**

1. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
2. **Settings → Secrets and variables → Actions → Variables → New repository variable:** name `PAGES_ENABLED`,
   value `true`.
3. Deploy: **Actions → pages → Run workflow** on `main` (or push to `main`). The page is then at
   https://john-bishara.github.io/p2-support-agent/.

The same from the command line with an existing `gh` login (not run by Claude):

```bash
gh api -X POST repos/john-bishara/p2-support-agent/pages -f build_type=workflow
gh variable set PAGES_ENABLED --body true --repo john-bishara/p2-support-agent
gh workflow run pages.yml --repo john-bishara/p2-support-agent
```

Build and look at it locally: `uv run --project api python scripts/build_site.py`, then
`uv run --project api python scripts/serve_site.py` and open http://127.0.0.1:8000/. Use this server rather than
`python -m http.server`: it sends `.mjs` as JavaScript and `.wasm` as `application/wasm` (Windows can map `.mjs`
to text/plain, and the page then cannot load Pyodide).

## The server demo (Docker)

**Status: not deployed.** Everything below is ready; the owner deploys it (it needs a host and a domain).

## What the public demo is

A read-only copy of the review screen with the 40 synthetic sample messages, checked once at start-up with the
recorded demo answers: **scripted drafts**, some deliberately bad, to show the checks blocking them. A visitor can open every draft, its evidence check and the monitoring page. Nothing can be
changed.

Turned on by `SUPPORT_AGENT_PUBLIC_DEMO=1` (set by `compose.public.yaml`). Then the app:

| Guarantee | How (code) | Test |
|---|---|---|
| Cannot spend API budget | Forced offline: the API key is never read, live mode cannot be chosen (`config.load_settings`) | `test_public_demo.py::test_settings_are_forced_safe`, `test_reads_work_without_login...` (fails if an Anthropic client is ever created) |
| Read-only | Every POST is refused with 403 before any handler runs: no ingest, approve, reject, login, knowledge-base question or webhook (`app.py` middleware) | `test_every_change_is_refused`, `test_approving_a_ready_draft_is_refused` |
| Rate limited | At most `SUPPORT_AGENT_RATE_LIMIT_PER_MIN` (default 120) requests per visitor IP per minute, then 429 (`ratelimit.py`) | `test_rate_limit_per_client_ip` |
| No secrets on the host | Intercom and WhatsApp secrets and the demo passwords are switched off | `test_settings_are_forced_safe` |
| No login | Every visitor reads as the `agent` role; there is nothing to sign in to | `test_reads_work_without_login...` |

The data lives in memory (tmpfs): every restart starts from the same clean demo.

## Deploy (one command)

On a small Linux host (1 vCPU / 1 GB is enough) with Docker and the Compose plugin, a DNS A record for your domain
pointing at it, and ports 80 and 443 open:

```bash
git clone https://github.com/john-bishara/p2-support-agent.git && cd p2-support-agent
DEMO_DOMAIN=demo.example.com docker compose -f compose.yaml -f compose.public.yaml up -d --build
```

Caddy gets a Let's Encrypt certificate for `DEMO_DOMAIN` and forwards HTTPS to the UI. The API and the UI publish
their ports on 127.0.0.1 only; Caddy (80/443) is the only public entry.

Check it:

```bash
curl -s https://demo.example.com/api/mode    # "mode": "offline", "public_demo": true
curl -s -X POST https://demo.example.com/api/messages/ingest -H 'content-type: application/json' -d '{}'   # 403
```

Update: `git pull`, then the same `docker compose ... up -d --build`. Stop: `docker compose -f compose.yaml -f
compose.public.yaml down`.

## Owner TODOs (not done by Claude)

- [ ] In-browser demo: Settings → Pages → Source: GitHub Actions, set the variable `PAGES_ENABLED` = `true`, then
  run the `pages` workflow (steps at the top of this file).
- [ ] Choose a host (any small VPS with Docker) and a domain; create the DNS record.
- [ ] Run the command above. Open the site, check the read-only banner, and that "Approve reply" is disabled.
- [ ] Put the link at the top of the README.

## Not part of the public demo

- **Live mode** (paid Anthropic calls) is for a private run only: `SUPPORT_AGENT_MODE=live` with
  `ANTHROPIC_API_KEY` in `.env`, on your own machine. See `docs/EVAL.md`.
- **Intercom** needs a dev workspace and an app in the Intercom Developer Hub (access token, client secret, admin
  id in `.env`), and the webhook receiver (`intercom_webhook.py`) must be written first. The webhook URL is
  `https://<host>/api/channels/intercom/webhook` (the UI proxy passes the signature header and the raw body on to
  the API); it must run on a private, non-demo deployment, because the public
  demo refuses every POST.
- **A real team deployment** would set the two password hashes and a session secret (`.env.example`),
  `SUPPORT_AGENT_COOKIE_SECURE=1`, and would still need SSO, backups and monitoring.
