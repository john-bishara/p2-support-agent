# p2-support-agent v2: design rulings (7 Dec 2026)

Short on purpose. The blueprint (`BLUEPRINT.md`) is the spec; `V2-RULES.md` overrides it. Each ruling: **what — why —
cost if wrong**. Library facts checked in Context7 on 2026-12-07 are marked (C7).

## Rulings on the open points

1. **Layout: additive, not a move.** New code goes in `backend/` (Python package `support_v2`) and `frontend/`
   (React + TypeScript, Vite). `api/`, `ui/`, `site/`, `fixtures/` and `docs/eval/` stay byte-identical; `backend`
   depends on the v1 package (`api/`, `support_agent`) as a path dependency and reuses its checks (masking, escalation
   rules, grounding, policy guard). — Why: v1's CI pins `docs/eval` byte for byte, the Pages demo (Pyodide) runs the
   v1 modules unchanged, and 420+ v1 tests stay meaningful. Moving them would put the live demo at risk for no
   functional gain. — Cost if wrong: two Python packages side by side; a later consolidation is a mechanical move.

2. **Semantic-cache embedding model: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` via fastembed
   (384 dims, ~0.22 GB, ~50 languages, ONNX, CPU) (C7).** — Why: the tickets are German and English; `bge-small-en`
   is English-only and `bge-m3` (~2.2 GB) is heavy for a laptop demo. It is free and local. — Cost if wrong: a
   lower-quality match; the cosine threshold (default 0.94, configurable) is measured on `fixtures/kb_eval` for false
   hits before any claim, and swapping the model only changes one setting and the stored vectors.
   **Superseded 2026-12-08:** the semantic tier was removed (0/16 dev hits, 0/30 held-out, and held-out is spent);
   the cache is exact-only.
   The app no longer loads fastembed at all: the shipped learned guard is Wolf small (onnxruntime). See DECISIONS.

3. **Where the FAQ vectors live: in-process (numpy), not Redis vector search.** The stock `redis:7` image has no
   vector index (that needs Redis Stack / Redis 8's query engine). The FAQ set is small (tens of entries), so a
   cosine scan in memory is microseconds. Redis holds the exact SHA-256 cache, the rate limiter and the token budget.
   (Moot since 2026-12-08: no FAQ vectors are kept; see ruling 2.)
   — Cost if wrong: thousands of FAQ entries would need pgvector or Redis 8; the cache interface hides it.

4. **Cache safety: only general policy answers are cached, never customer-specific ones.** The cache sits after
   masking and is consulted only when the message names no order, slot or amount; an answer is stored only if it came
   from the FAQ/knowledge base with a verified quote. — Why: an exact-hash hit on an order answer would leak one
   customer's data to another. — Cost if wrong: a lower hit rate (fine).

5. **Langfuse: self-hosted in Docker, behind the compose profile `observability`, off by default.** (Task 12: the
   profile runs Langfuse **v4**, because the installed SDK 5.x needs a v4 server; see docs/DECISIONS.md.) Langfuse v3
   self-hosted needs web + worker + Postgres + ClickHouse + Redis + MinIO; headless initialisation
   (`LANGFUSE_INIT_*`) creates a local org, project and API keys at start-up, so no account sign-up is needed (C7).
   Tracing is a no-op when `LANGFUSE_PUBLIC_KEY` is unset. — Why: John has no budget and the cloud tier needs his
   account; six extra containers must not be a precondition for `docker compose up`. — Cost if wrong: if the
   self-hosted stack is too heavy on his laptop, the same SDK points at the cloud free tier with his keys (his account).

6. **WhatsApp stays simulated.** `POST /api/v1/webhooks/whatsapp` verifies Meta's `X-Hub-Signature-256`
   (HMAC-SHA256 of the raw body), stores the payload in Postgres before processing and retries failures; nothing is
   sent. Labelled "simulated" in the UI and docs. — Why: no Meta keys. — Cost if wrong: none until John adds keys.

7. **LangGraph runtime context carries `customer_id`.** The graph is compiled with a `context_schema`; nodes read
   `runtime.context` (C7: current LangGraph passes run-time values through `context=`, not `config["configurable"]`).
   Tool schemas shown to the model have no `customer_id` argument at all; the tool wrapper adds it from the context.
   — Why: an argument the model never sees cannot be forged by a prompt. — Cost if wrong: none for safety; if the API
   changes, the injection point is one function.

8. **Two entry points, one graph.** The same LangGraph support graph serves the chat (WebSocket) and the ticket
   benchmarks. For tickets it calls v1's classify and draft prompts unchanged, so the 2026-12-03 recordings replay
   with matching prompt hashes. — Why: the 30/180 benchmarks must be re-run, not rewritten, and a re-run that costs
   $0 is possible only if the prompts match. — Cost if wrong: if a v2 node changes a prompt, every recording goes
   stale and fails closed; CI would show it at once.

9. **Benchmark reporting: two labelled results.** (a) A $0 replay of the recorded 2026-12-03 model answers through
   the v2 graph (a regression check of the v2 code; no model is called) and (b) a live run only with John's key, with
   the cost estimated first and a hard cap in code (stop for John above $2). Until the key exists, README-v2 says (b)
   is waiting on it. "v2" in v1's eval files means the 180-ticket set; README-v2 says "held-out v2 set (180)" to keep
   the two apart.

10. **Offline chat without a key: a deterministic template responder, labelled.** The chat UI works with no key: the
    guarded graph runs, tools run against Postgres, and the reply text comes from fixed templates filled from tool
    results, streamed in chunks and labelled "offline template (no model)". With a key, Claude streams the reply. —
    Why: John has no key in CI and the demo must run offline. — Cost if wrong: none; it is labelled.

11. **Injection classifier: deterministic patterns plus the v1 OWASP/ATLAS phrases, no model.** It flags, and the
    graph routes flagged messages to a human; it never lets an action through. — Why: $0, testable, and the
    server-side `customer_id` plus the deterministic refund rules are the real defence. — Cost if wrong: misses new
    phrasings (measured on the 25-prompt red-team set; failures reported, not hidden).

12. **Refunds are deterministic.** `evaluate_refund` decides by code (delivered ≤ 14 days ago and ≤ €50 → standard;
    else → single-use approval token, 15-minute expiry, SHA-256 hash stored). The model only explains the decision.
    v1's policy file says 30-day return window; the blueprint's 14 days applies only to v2's *automatic standard
    refund* (older deliveries still go to a person, not refused), so the two do not conflict.
    Refund money is never moved: an approved refund becomes a `refund_ledger` row (`approved`), as in v1's outbox.

13. **Ports and project name.** Compose project `p2v2`; host ports on 127.0.0.1 only: api 8022, frontend 5182,
    Postgres 55432, Redis 56379, Langfuse 3022 (5432 is taken by another local project, and p4 runs in parallel).

14. **WebSocket only, no SSE.** The blueprint's stack line says "WebSockets + SSE", but its contract (section 4)
    lists only `WS /ws/v1/chat/{session_id}`, and one streaming transport is enough for the chat. — Cost if wrong: a
    client that cannot open a WebSocket gets no stream; an SSE endpoint over the same `run_turn` generator would be a
    small addition.

## Rules that supersede older repo rules
- The blueprint (approved 7 Dec) overrides v1 `SPEC.md`'s "no LangGraph / no Langfuse".
- `V2-RULES.md` asks for local commits on `v2`; the repo's `CLAUDE.md` says "never commit without John's OK". The
  auto-mode permission check blocked a local commit on 2026-12-07. Commits on `v2` are made only with John's OK; the
  task commits now exist on the branch (`git log v2`).
- v1's untracked `CLAUDE.md`, `PLAN.md`, `DECISIONS.md` and `.claude/checks.json` are shared with the `main`
  checkout: the v2 plan lives in `docs/v2/PLAN.md` and the "why" notes in `docs/DECISIONS.md`.

## Data
All customers, orders, slots and tickets are synthetic. The v2 seed reuses v1's synthetic orders (`fixtures/orders.json`)
and adds synthetic delivery slots.
