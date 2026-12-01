# Preflight (Step 0) — 2026-12-01

| Check | Result |
|---|---|
| Free disk (E:) | 56 GB of 280 GB (min 20 GB) — OK |
| Docker | client 29.10.1 / server 29.10.1, Linux engine; Compose v5.8.1 (first attempt failed: engine not running; user started Docker Desktop) |
| Python (system) | 3.13.17 |
| Python (project) | 3.12 via uv (`%APPDATA%\uv\python\cpython-3.12-...`) |
| uv | 0.13.9 |
| Node / npm | v22.23.2 / 10.9.8 |
| git | 2.56.1.windows.1 |
| Secret scan | gitleaks/detect-secrets not on PATH; use `detect-secrets` as a uv dev dependency, run as module (LESSONS: App Control blocks .exe shims) |
| `node --test` with TS type stripping | probed OK (used for UI unit tests instead of vitest, per LESSONS) |
| Plugins present | superpowers, context7, frontend-design, code-simplifier, playwright, code-review, claude-code-setup, typescript-lsp, security-guidance |
| playwright MCP | unpinned `@playwright/mcp@latest`; resolved version recorded at Step 7 |
| LIVE_KEY_ENV (`ANTHROPIC_API_KEY`) | expected unset → offline mode |

## Lessons applied from ../program/LESSONS.md
- Python tools run as modules: `uv run --project api python -m pytest|ruff|mypy|detect_secrets...`.
- UI unit tests use `node --test` (no vitest / native rollup add-on).
- Never `uv sync --no-dev` against the dev venv.
- Code written with Write/Edit tools; non-ASCII fixtures generated via script with escapes.
- `npm install` and first `docker compose build` started early in the background.
- Content-level (golden) assertions, not only shape; n8n export checked structurally on real node graph.
- Approval-gate threat model: tokens bound to a hash of the approved content, minting only via the
  approval endpoint with a role, ports bound to 127.0.0.1, Host + frame-ancestors headers.
- `.claude/agents/security-auditor.md` created before the plan so it is loadable.
- Fresh-subagent review after the backend step and at the end.
- Secret-looking test literals kept on their own line with the allowlist pragma.
- `.claude/settings.json` permission writes are blocked in auto mode → proposals logged, not retried.
- Git identity: repo-local GitHub no-reply address; no personal email/phone in tracked files; README contact = LinkedIn only.

## Step 7 note
- playwright MCP: unpinned `@playwright/mcp@latest`; the resolved version was not discoverable from the npm cache on this machine (the MCP server is launched by the plugin). QA ran on 2026-12-01 with Chromium via that server.
