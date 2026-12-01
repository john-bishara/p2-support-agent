# TASKS (R = required, O = optional)

## Step 1: Plan and scaffold
- [x] [S1][R] Write ARCHITECTURE.md, TASKS.md, docs/BUDGET.md (start time), docs/STATE.md
- [x] [S1][R] git init; repo-local identity (GitHub no-reply); start npm install + docker base pulls in background
- [x] [S1][R] Manifests: api/pyproject.toml (fastapi, uvicorn, mcp, pydantic, pyyaml, anthropic; dev: pytest, httpx, ruff, mypy, detect-secrets), ui/package.json
- [x] [S1][R] Verify every recorded command runs (even if tests are empty)
- [x] [S1][R] .gitignore (.env, data/, outbox/, node_modules, .venv), .env.example (ANTHROPIC_API_KEY= only), LICENSE (MIT), .github/workflows/ci.yml
- [x] [S1][R] detect-secrets baseline + .git/hooks/pre-commit (scan only, never tests); run once
- [x] [S1][R] security-auditor subagent (created in Step 0; verify loadable)
- [x] [S1][R] Setup run 1 -> docs/setup/run-1.diff; apply/reject per rules; log in ARCHITECTURE.md
- [x] [S1][R] Commit "chore: scaffold and control plane"

## Step 2: Failing tests first
- [x] [S2][R] docs/FIXTURE_SCHEMA.md + label vocabulary (final; order IDs #1001–#1060)
- [x] [S2][R] Synthetic fixtures: 60 orders, 30 products, DE/EN policies, 40 inbox msgs (3 injection, 4 escalation, 2 malformed, 1 hallucinated date, #1043 status, #1027 €80 injection, ≤cap return), inbox recordings
- [x] [S2][R] Fresh subagent A writes fixtures/heldout/ (30 msgs + labels) from schema + vocab + criteria only
- [x] [S2][R] Red tests for criteria 1–10 (content-level assertions); confirm they fail on missing behaviour, not import errors
- [x] [S2][R] Secret scan; commit "test: acceptance criteria (red)"

## Step 3: Core backend
- [x] [S3][R] Config, models, FixtureShopClient, SQLite, offline RecordedLLM + masked request log
- [x] [S3][R] BM25 + shop-readonly MCP server (no mutating tools; tool results recorded on drafts)
- [x] [S3][R] PII masking (names, emails, phones, IBANs)
- [x] [S3][R] Escalation keyword list DE/EN with reason labels
- [x] [S3][R] Grounding checker (DE/EN formats, fail closed)
- [x] [S3][R] Policy guard + injection handling
- [x] [S3][R] Approvals: roles, token mint/verify, shop-actions MCP server, outbox, audit log
- [x] [S3][R] Pipeline + FastAPI endpoints + security middleware; offline demo test
- [x] [S3][R] Live mode behind flag (AnthropicLLM, spend tracking); live smoke test (skipped + logged without key)
- [x] [S3][R] Prompt bundle export; fresh subagent B records held-out outputs
- [x] [S3][R] Eval harness -> docs/eval/baseline.json (offline); commit baseline
- [x] [S3][R] Dockerfiles, .dockerignore, compose.yaml, test-docker passes; Dockerfile/.dockerignore inspection test
- [x] [S3][R] demo-local launcher + health test
- [x] [S3][R] n8n workflow export + path test (no send without Wait)
- [x] [S3][R] Fresh-subagent review of backend diff (LESSONS); fix or log

## Step 4: Security check
- [x] [S4][R] Run security-auditor; fix each finding (one commit each); log rejects in docs/SECURITY.md

## Step 5: Setup run 2 and architecture check
- [x] [S5][R] Setup run 2 -> docs/setup/run-2.diff; log; hooks/allowlist match recorded commands
- [x] [S5][R] Compare code vs ARCHITECTURE.md; fix + log; commit "docs: architecture check before UI"

## Step 6: UI
- [x] [S6][R] Next.js UI: mode badge, inbox with intent badges/counts, draft review with grounding tick + KI-generiert label, approve/reject, role switch, approvals, outbox + audit, ROI panel (editable, labelled estimates)
- [x] [S6][R] UI unit tests (node --test): roi, labels
- [x] [S6][R] test-offline, typecheck, lint pass; code-simplifier; re-test; commit
- [ ] [S6][O] CI e2e Playwright smoke test — SKIPPED (optional; budget kept for required QA; Step 7 Playwright MCP QA covers the flow)
- [x] [S6][O] Extra UI polish (compact queue, sticky notices)

## Step 7: Browser QA and README
- [x] [S7][R] Playwright MCP run of DEMO_SCRIPT at 1440 px and 390 px; fix layout bugs (commit each)
- [x] [S7][R] Screenshots to docs/media/
- [ ] [S7][O] GIF to docs/media/ — SKIPPED (optional; Playwright MCP here records no video)
- [x] [S7][R] README (all sections; "mechanism demo on synthetic data"; "structure-tested, not import-tested in n8n"; LinkedIn contact only)
- [x] [S7][R] docs/COMPLIANCE.md complete
- [x] [S7][R] security-auditor final sign-off in docs/SECURITY.md; commit

## Step 8: Review, DoD, retro
- [x] [S8][R] /code-review or fresh read-only subagent on scaffold..HEAD; fix or log
- [x] [S8][R] Check every DoD item; final docs/BUDGET.md
- [x] [S8][R] docs/RETRO.md + ../program/LESSONS.md; commit; stop
