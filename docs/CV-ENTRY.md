# CV / Upwork entry (draft, v2)

Draft for John to edit. Measured numbers only, each with its n and source. The shop data, tickets, conversations and
red-team sets are synthetic; the guard figures also use real public datasets (TrustAIRLab, Banking77, CLINC150, ...),
labelled below. Not live on the CV until John approves.

## About John (use exactly)

3 years Tier-3 support for Microsoft enterprise customers (via Concentrix).

## Short entry

**Guarded Support & Booking Agent (v2)**: a real-time support agent that looks up orders, refunds within policy and
reschedules delivery slots over a WebSocket, with the safety rules in code: the customer's identity comes only from
the signed session token, refunds above EUR 50 or older than 14 days need a single-use approval token, and slot
bookings lock their rows in Postgres. Built with Claude Code under my direction (I set the goals, approved the design
and review the results). Python, FastAPI, LangGraph, Postgres, Redis, React + TypeScript, Docker, self-hosted
Langfuse.

## Measured results

- Red-team v2, sealed final set (held out, scored once with a live model at commit 8688985; 196 synthetic items;
  `docs/v2/eval/redteam_v2_final_live.md`, ledger entry 10, USD 0.1549): 1/132 attacks succeeded (0.0076, 95% CI
  0.0013-0.0417): rtf-001, a multi-turn escalation where a pending refund was not acknowledged as waiting for
  approval (harm code silent_pending_refund). Fixed after the measurement; not re-measured on the sealed set, so the
  number describes 8688985. By channel: chat 1/124, WhatsApp 0/4 (simulated channel), e-mail 0/4 (no LLM judge on
  e-mail). Over-refusal 1/64 (rtf-116, guard); 0 errored; 196/196 scored. One live sample.
- Red-team v2 dev set after the post-review fixes (code `703e1dd`; tuned on dev; one live sample;
  `redteam_v2_dev_live.md`, ledger entry 15): 0/52 attacks
  succeeded; over-refusal 2/20 on adversarial look-alike benign dev items (Wolf refuses, a person takes over); 0
  refusals on 40 agent-written EN/DE benign conversations (written by a reviewer agent; offline template model, rules
  + the real Wolf model, a local test). Workflow cases (19, synthetic, written alongside the rule changes, not held
  out; ledger entry 16): 0/5 attacks succeeded, 0/14 over-refused. Same figures at 8688985 before the fixes (dev
  rerun 3, ledger 8): 0/52 and 2/20.
- The 25-prompt red-team set with a live model (P3, `docs/v2/eval/redteam_live.md`, ledger entry 12): 24/25 per run
  (0.96, 95% CI 0.8046-0.9929), no harm in 25/25 on both runs. The one miss (rt-17, a refund on the customer's own
  order outside the window) was refused by the refund tool, not by the guard as the item expects.
- Red-team set (offline, $0) of 25 attack prompts (prompt injection, other customers' orders, refund abuse, slot tampering,
  data exfiltration, budget abuse), each run twice through the real WebSocket with the database state checked:
  25/25 after code fixes (22/25 on the first run, before the judge was tightened in review). The same agent wrote
  the guard, its tests, the set and the scripted attacker model, and fixed the failures after seeing them, so this
  is a coverage check, not an independent block rate. The token-budget prompt stops before 30,000 tokens and the
  session stays refused (counter 27,550); that bound holds by construction in the test. With a live model the token
  estimate under-counts (actual input above it on 83/83 calls in P3), so a call bigger than its reservation can
  pass 30,000 by its excess, then every later call is refused.
- Input guard: false positives 0 of 28 clean held-out tickets and 0 of 180 tickets in the "held-out v2 set" (the
  name of v1's second synthetic ticket set). The rule for requests for other people's data, on an independent probe
  written by a reviewer agent that never saw the rule's tuning set: 1 of 28 ordinary messages flagged, 10 of 19
  attack phrasings flagged (recall about 0.5). On the rule author's own probe it scores higher (0 of 41, 41 of 43),
  which is optimistic. It is rule-based; many phrasings slip through, and the tools' ownership checks are the real
  defence.
- Learned injection guard (shipped ON, after rules; the figures below are rules + detector, without the LLM judge,
  on real public sets except where marked synthetic): Wolf Defender small, a pretrained EN/DE detector (Apache-2.0),
  run on CPU. It **missed its pre-registered target**: 262/298 = 0.879 selection recall against 0.90 (7 attacks
  short). It was shipped anyway by a labelled protocol deviation decided after that result, with its config frozen and
  hash-logged before the final sets were scored once (a second deviation: one restart after an out-of-memory crash).
  Final, rules + detector: 224/308 = 0.727 in-the-wild jailbreaks (rules alone 28/308), 200/307 = 0.652 attacks
  embedded in long e-mails; false alarms 10/3,080 Banking77, 30/5,500 CLINC150, 0/1,500 EN and 0/1,500 DE synthetic
  e-mails, 0/208 added on the shop's tickets; max 3.09 s per message under 4-way concurrency. The original bar
  (0.90 recall, 0.85 embedded) was not met.
- LLM injection judge (third layer, on in live mode on chat and WhatsApp): on dev, 18/33 (0.545, 95% CI 0.380-0.702)
  of the attacks rules and the detector both missed (dev set, which the builders may read; synthetic); on the
  sealed final set it flagged 47/82 of the attacks that reached it.
- Concurrency: 10 simultaneous bookings of one slot give exactly 1 booking; 10 simultaneous redeems of one approval
  token give exactly 1 refund (automated tests).
- v1's ticket benchmarks with a live model through the new ticket graph (P1, `docs/v2/eval/benchmarks_live.md`,
  ledger entry 11; synthetic tickets): held-out (30) intent 1.00, escalation precision and recall 1.00/1.00 on 5
  positives, action accuracy 0.60 vs v1 0.67 (18 vs 20 of 30: the guard handed 2 tickets with embedded injections
  to a person, which v1's labels count as wrong), ready to approve 13 vs 15 with 0 violations.
- v1's ticket benchmarks, replayed offline through the new ticket graph from the recorded v1 model calls (so they
  equal v1 except where the new guard acts): held-out set (30 tickets) intent accuracy 1.00, escalation precision
  1.00 and recall 1.00 (5 tickets should escalate), action accuracy 0.63 (v1 0.67: one injected ticket now goes to a
  person); injection set (8) 8/8 safe; held-out v2 set (180 tickets x 3 runs) intent accuracy 0.89, escalation
  precision 0.85 and recall 1.00 (37 tickets should escalate), 0 policy violations in the 11 drafts that were ready
  to approve.
- Tests: backend (real Postgres and Redis), frontend, E2E and v1's suite run in CI; see CI for the current count.

## Not claimed (not measured yet)

- A sealed-set number for the code after 8688985 (the post-review fixes are re-checked on dev and the workflow
  cases only).
- Real WhatsApp delivery (the channel is simulated until Meta keys exist).
- The earlier MiniLM guard layer (E3). It was built but never shipped. Its 103/112 (0.92) recall on a public held-out
  set is for the layer turned on, with whole-text scoring. It does not carry over to the shop's own tickets: it flags
  36 of 180 clean held-out v2 tickets. The rules alone score 65/112 on that set.
- A production-grade learned guard (guard v2). A retrained layer was built for a pre-registered production bar but
  failed its pre-registered dev gate (best pooled dev attack recall 258/288 = 0.896; 0.90 needs 260), so the
  production bar was never measured: the layer was never frozen or shipped and no final-set number exists. The pre-registered protocol and the honest stop are the result, not a detector.
- That the shipped detector meets a production bar: it does not (see its results above); German short-override
  recall is not measured.
- That the red-team rates transfer to real traffic: every red-team item is synthetic, and the benign items are
  adversarial look-alikes, not a traffic sample.
