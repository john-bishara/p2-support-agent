# STATE

- Step: 8 complete (stopped).
- Last commit: chore: final verification, budget and state
- Next: nothing in this run. Suggested follow-ups: run live mode with a key and commit docs/eval/live.json;
  optional CI e2e Playwright smoke test; nonce-based CSP for the UI.

## Definition of done (F3), re-verified 11:07 EST (fresh runs)
- [x] test-offline passes (pytest 153 passed; UI node --test 7 passed). test-live: 1 skipped, logged (no key).
- [x] Offline demo runs with no API key via the recorded `demo` command (`docker compose up --build`); test-docker passed
      (both healthchecks, /api/health through the UI proxy); demo-local health test passes; DEMO_SCRIPT walked with
      Playwright MCP at 1440 px and 390 px on the Docker build.
- [x] Every acceptance criterion (1–10) has passing tests (api/tests/test_c1…c10, test_demo_and_http, test_review_fixes).
- [x] ARCHITECTURE.md matches the code (Step 5 check); decisions D1–D20 logged; review/security outcomes in docs/SECURITY.md.
- [x] Both setup diffs saved (docs/setup/run-1.diff, run-2.diff); applied/rejected logged in ARCHITECTURE.md.
- [x] docs/SECURITY.md has SIGN-OFF: yes; every finding fixed or logged with a reason (incl. /code-review CR1–CR6, all fixed).
- [x] docs/COMPLIANCE.md complete; fixtures synthetic; external actions need human approval (outbox only, nothing sent/paid).
- [x] Secret scan clean (detect-secrets over all tracked files, exit 0); .env ignored by git and both .dockerignore files.
- [x] README (all sections), screenshots (docs/media, 9, taken on the final Docker image), LICENSE (MIT), CI workflow exist.
- [x] BUDGET.md, RETRO.md and ../program/LESSONS.md updated.
