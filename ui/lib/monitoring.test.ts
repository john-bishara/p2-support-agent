import { test } from "node:test";
import assert from "node:assert/strict";
import { formatUsd, percentile, reasonKey, summarize, type Run } from "./monitoring.ts";

function run(over: Partial<Run>): Run {
  return {
    ts: "2026-12-01T10:00:00+00:00", message_id: "m", channel: "email", status: "ready_to_approve", intent: "order_status",
    escalation_reason: null, first_reason: null, mode: "offline", ai_output: true, processing_ms: 10, model_calls: 2,
    input_tokens: 500, output_tokens: 50, cost_usd: 0.0001, ...over,
  };
}

test("percentile uses nearest rank and ignores missing values", () => {
  assert.equal(percentile([], 50), 0);
  assert.equal(percentile([5, 1, 3, 2, 4], 50), 3);
  assert.equal(percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 100], 95), 100);
  assert.equal(percentile([Number.NaN, 7], 50), 7);
});

test("reasons are grouped without the customer-specific tail", () => {
  assert.equal(reasonKey("escalated to human: legal threat (matched: anwalt)"), "escalated to human: legal threat");
  assert.equal(reasonKey("needs human: no AI output (timeout)"), "needs human: no AI output");
});

test("summary counts outcomes, channels, hand-offs and cost per ticket", () => {
  const s = summarize([
    run({ processing_ms: 10 }),
    run({ status: "needs_human", first_reason: "Blocked: date not found in order data", processing_ms: 30 }),
    run({ status: "needs_human", first_reason: "Blocked: date not found in order data", channel: "whatsapp", processing_ms: 20 }),
    run({ status: "escalated", first_reason: "escalated to human: legal threat (matched: anwalt)", ai_output: true, cost_usd: 0.00005, processing_ms: 5 }),
  ]);
  assert.equal(s.runs, 4);
  assert.equal(s.ready, 1);
  assert.equal(s.escalated, 1);
  assert.equal(s.handOffRate, 0.75);
  assert.deepEqual(s.byChannel, { email: 3, whatsapp: 1 });
  assert.equal(s.topReasons[0].reason, "Blocked: date not found in order data");
  assert.equal(s.topReasons[0].count, 2);
  assert.equal(s.p50Ms, 10);
  assert.ok(Math.abs((s.costPerTicketUsd ?? 0) - 0.0000875) < 1e-12);
});

test("an empty log gives zeros, never NaN", () => {
  const s = summarize([]);
  assert.equal(s.runs, 0);
  assert.equal(s.costPerTicketUsd, null);
  assert.equal(s.escalationRate, 0);
});

test("runs without measured usage are left out of the cost, never counted as $0", () => {
  const s = summarize([run({ cost_usd: 0.0002 }), run({ cost_usd: null, input_tokens: null, output_tokens: null })]);
  assert.equal(s.measuredRuns, 1);
  assert.ok(Math.abs((s.costPerTicketUsd ?? 0) - 0.0002) < 1e-12);
  assert.equal(summarize([run({ cost_usd: null })]).costPerTicketUsd, null);
});

test("usd formatting keeps tiny amounts readable", () => {
  assert.equal(formatUsd(null), "not measured");
  assert.equal(formatUsd(0), "$0");
  assert.equal(formatUsd(0.000151), "$0.000151");
  assert.equal(formatUsd(1.5), "$1.50");
});
