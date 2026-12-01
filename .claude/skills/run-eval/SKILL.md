---
name: run-eval
description: Run the recorded offline evaluation and summarise docs/eval/baseline.json (held-out and inbox splits).
disable-model-invocation: true
---

1. Run exactly the recorded command (ARCHITECTURE.md, "Commands" → eval):
   `uv run --project api python -m support_agent.eval`
2. Read `docs/eval/baseline.json` and report, per split: intent accuracy, escalation recall, grounding-block rate,
   allowed-action accuracy, and policy violations that reached "ready to approve" (must be 0).
3. List the held-out messages whose actions differ from their labels (from `per_message`).
4. Do not edit fixtures, labels or recordings to change the numbers.
