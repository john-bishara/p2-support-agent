---
name: support-agent-invariants
description: Background invariants for the Guarded Support & Order Agent. Use when editing pipeline, grounding, policy guard, approvals or MCP server code.
user-invocable: false
---

Invariants that every change must keep:

- Guardrails FAIL CLOSED. Malformed or unparsable model output, extraction errors and unknown values block a draft (`needs_human`); they never pass.
- `shop-readonly` exposes only read tools. Mutations live only in `shop-actions` and need a single-use, content-hash-bound, role-bound approval token minted server-side on human approval.
- Tool calls are chosen by the deterministic orchestrator, never by the model. Every draft records the tool results it used.
- Only masked text (names, emails, phones, IBANs) goes into LLM requests and the request log.
- Nothing is sent or paid. Approved items go to `outbox/` only.
- Use only the commands recorded under "Commands" in ARCHITECTURE.md.
- Fixtures are synthetic ("Beispiel Outdoor GmbH"); never add real personal data.
