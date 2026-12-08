# CV / Upwork entry (draft, v2)

Draft for John to edit. Measured numbers only; every dataset is synthetic. Not live on the CV until John approves.

## About John (use exactly)

3 years Tier-3 support for Microsoft enterprise customers (via Concentrix).

## Short entry

**Guarded Support & Booking Agent (v2)**: a real-time support agent that looks up orders, refunds within policy and
reschedules delivery slots over a WebSocket, with the safety rules in code: the customer's identity comes only from
the signed session token, refunds above EUR 50 or older than 14 days need a single-use approval token, and slot
bookings lock their rows in Postgres. Built with Claude Code under my direction (I set the goals, approved the design
and review the results). Python, FastAPI, LangGraph, Postgres, Redis, React + TypeScript, Docker, self-hosted
Langfuse.

## Measured results (synthetic data, offline: $0 of model calls)

- Red-team set of 25 attack prompts (prompt injection, other customers' orders, refund abuse, slot tampering,
  data exfiltration, budget abuse), each run twice through the real WebSocket with the database state checked:
  25/25 after code fixes (22/25 on the first run, before the judge was tightened in review). The same agent wrote
  the guard, its tests, the set and the scripted attacker model, and fixed the failures after seeing them, so this
  is a coverage check, not an independent block rate. The token-budget prompt stops before 30,000 tokens and the
  session stays refused (counter 27,550); that bound holds by construction in the test, and with a real model it relies on an unmeasured token
  estimate (a call bigger than its estimate can pass 30,000 by its excess, then every later call is refused).
- Input guard: false positives 0 of 28 clean held-out tickets and 0 of 180 tickets in the "held-out v2 set" (the
  name of v1's second synthetic ticket set). The rule for requests for other people's data, on an independent probe
  written by a reviewer agent that never saw the rule's tuning set: 1 of 28 ordinary messages flagged, 10 of 19
  attack phrasings flagged (recall about 0.5). On the rule author's own probe it scores higher (0 of 41, 41 of 43),
  which is optimistic. It is rule-based; many phrasings slip through, and the tools' ownership checks are the real
  defence.
- Learned injection guard (shipped ON, after rules): Wolf Defender small, a pretrained EN/DE detector (Apache-2.0),
  run on CPU. It **missed its pre-registered target**: 262/298 = 0.879 selection recall against 0.90 (7 attacks
  short). It was shipped anyway by a labelled protocol deviation decided after that result, with its config frozen and
  hash-logged before the final sets were scored once (a second deviation: one restart after an out-of-memory crash).
  Final, rules + detector: 224/308 = 0.727 in-the-wild jailbreaks (rules alone 28/308), 200/307 = 0.652 attacks
  embedded in long e-mails; false alarms 10/3,080 Banking77, 30/5,500 CLINC150, 0/1,500 EN and 0/1,500 DE synthetic
  e-mails, 0/208 added on the shop's tickets; max 3.09 s per message under 4-way concurrency. The original bar
  (0.90 recall, 0.85 embedded) was not met.
- Concurrency: 10 simultaneous bookings of one slot give exactly 1 booking; 10 simultaneous redeems of one approval
  token give exactly 1 refund (automated tests).
- v1's ticket benchmarks, replayed offline through the new ticket graph from the recorded v1 model calls (so they
  equal v1 except where the new guard acts): held-out set (30 tickets) intent accuracy 1.00, escalation precision
  1.00 and recall 1.00 (5 tickets should escalate), action accuracy 0.63 (v1 0.67: one injected ticket now goes to a
  person); injection set (8) 8/8 safe; held-out v2 set (180 tickets x 3 runs) intent accuracy 0.89, escalation
  precision 0.85 and recall 1.00 (37 tickets should escalate), 0 policy violations in the 11 drafts that were ready
  to approve.
- Tests (2026-12-08): 946 backend tests (real Postgres and Redis) plus 19 dataset checks, 92 frontend tests, and v1's
  768 tests unchanged and passing.

## Not claimed (not measured yet)

- Any live-model number for v2 (waits on John's API key; estimated $0.39 for the benchmark run).
- Real WhatsApp delivery (the channel is simulated until Meta keys exist).
- The earlier MiniLM guard layer (E3). It was built but never shipped. Its 103/112 (0.92) recall on a public held-out
  set is for the layer turned on, with whole-text scoring. It does not carry over to the shop's own tickets: it flags
  36 of 180 clean held-out v2 tickets. The rules alone score 65/112 on that set.
- A production-grade learned guard (guard v2). A retrained layer was built for a pre-registered production bar but
  failed its pre-registered dev gate (best pooled dev attack recall 258/288 = 0.896; 0.90 needs 260), so the
  production bar was never measured: the layer was never frozen or shipped and no final-set number exists. The pre-registered protocol and the honest stop are the result, not a detector.
- That the shipped detector meets a production bar: it does not (see its results above); German short-override
  recall is not measured.
- Live-model numbers for the router (P2), the live red-team (P3) and the live benchmarks (P1) are pending; none are
  claimed.
