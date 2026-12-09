import { describe, expect, it } from "vitest";
import { EVENT_TYPES, parseEvent } from "./events";

// Payloads copied from the server code (agent/graph.py, agent/tools.py, agent/refund_reply.py, agent/turn.py).
const valid: Record<string, unknown> = {
  token: { text: "Your order " },
  cache_hit: { kind: "policy", faq_id: "returns-window", score: 0.97 },
  guardrail_event: { kind: "pii_masked", counts: { email: 1 } },
  tool_result: { tool: "lookup_order", ok: true, needs_human: false, summary: "lookup_order: order A1 is shipped" },
  approval_queued: { ledger_id: 12, order_id: "A1001", amount_eur: 89.0 },
  done: { status: "answered", cost_usd: 0.0021, cache_hit: false, source: "model" },
  error: { code: "rate_limited", message: "Too many messages in a short time." },
  approval_decided: { refund_id: 12, order_id: "A1001", status: "approved" },
};

const frame = (type: string, payload: unknown) => JSON.stringify({ type, payload });

describe("parseEvent", () => {
  it("knows exactly the eight server event types", () => {
    expect([...EVENT_TYPES].sort()).toEqual(Object.keys(valid).sort());
  });

  it.each(Object.entries(valid))("accepts a %s event", (type, payload) => {
    expect(parseEvent(frame(type, payload))).toEqual({ type, payload });
  });

  it("drops a score even if a server sent one (the learned layer's score is server-side only)", () => {
    expect(parseEvent(frame("guardrail_event", { kind: "learned_injection", score: 0.93 }))).toEqual({
      type: "guardrail_event",
      payload: { kind: "learned_injection" },
    });
  });

  it("accepts guardrail kinds without extras (refusal codes arrive as kinds)", () => {
    expect(parseEvent(frame("guardrail_event", { kind: "rate_limited" }))).not.toBeNull();
  });

  it.each([
    ["unknown type", frame("debug", { text: "x" })],
    ["missing payload", JSON.stringify({ type: "token" })],
    ["payload not an object", frame("token", "hello")],
    ["token without text", frame("token", { value: "x" })],
    ["done with a string cost", frame("done", { ...(valid.done as object), cost_usd: "0.1" })],
    ["done with a negative cost", frame("done", { ...(valid.done as object), cost_usd: -1 })],
    ["tool_result without a tool name", frame("tool_result", { ok: true, summary: "x" })],
    ["approval_queued without an amount", frame("approval_queued", { ledger_id: 1, order_id: "A1" })],
    ["error without a message", frame("error", { code: "internal" })],
    ["approval_decided with an unknown status", frame("approval_decided", { refund_id: 1, order_id: "A1", status: "paid" })],
    ["approval_decided without a refund id", frame("approval_decided", { order_id: "A1", status: "approved" })],
    ["not JSON", "{oops"],
    ["a JSON array", "[1,2]"],
    ["JSON null", "null"],
  ])("rejects %s", (_label, raw) => {
    expect(parseEvent(raw)).toBeNull();
  });

  it("keeps only the known fields of a payload", () => {
    const event = parseEvent(frame("token", { text: "hi", html: "<b>x</b>" }));
    expect(event).toEqual({ type: "token", payload: { text: "hi" } });
  });
});
