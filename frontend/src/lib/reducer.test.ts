import { describe, expect, it } from "vitest";
import type { ChatEvent } from "./events";
import { initialState, reduce, totalCostUsd, type ChatState } from "./reducer";

const ev = (event: ChatEvent) => ({ kind: "event" as const, event });
const send = (text: string) => ({ kind: "user_sent" as const, text });

function run(...actions: Parameters<typeof reduce>[1][]): ChatState {
  return actions.reduce(reduce, initialState);
}

const done = (cost: number, extra: Partial<{ status: string; cache_hit: boolean }> = {}): ChatEvent => ({
  type: "done",
  payload: { status: "answered", cost_usd: cost, cache_hit: false, source: "model", ...extra },
});

describe("reduce", () => {
  it("appends token events to the current assistant bubble", () => {
    const state = run(
      send("where is my order?"),
      ev({ type: "token", payload: { text: "Your order " } }),
      ev({ type: "token", payload: { text: "is shipped." } }),
    );
    expect(state.turns).toHaveLength(1);
    expect(state.turns[0]?.assistantText).toBe("Your order is shipped.");
    expect(state.turns[0]?.done).toBeNull();
  });

  it("starts a new bubble for the next turn", () => {
    const state = run(
      send("a"),
      ev({ type: "token", payload: { text: "one" } }),
      ev(done(0)),
      send("b"),
      ev({ type: "token", payload: { text: "two" } }),
    );
    expect(state.turns.map((t) => t.assistantText)).toEqual(["one", "two"]);
  });

  it("marks the turn as a cache hit when cache_hit arrives", () => {
    const state = run(send("return window?"), ev({ type: "cache_hit", payload: { kind: "policy", faq_id: "f1", score: 0.96 } }));
    expect(state.turns[0]?.cacheHit).toEqual({ kind: "policy", faq_id: "f1", score: 0.96 });
  });

  it("sums payload.cost_usd of every done event", () => {
    const state = run(send("a"), ev(done(0.0012)), send("b"), ev(done(0.0003)), send("c"), ev(done(0)));
    expect(totalCostUsd(state)).toBeCloseTo(0.0015, 10);
  });

  it("logs every event of a turn for the inspector, in order", () => {
    const state = run(
      send("refund A1"),
      ev({ type: "tool_result", payload: { tool: "request_refund", ok: true, needs_human: true, summary: "s" } }),
      ev({ type: "approval_queued", payload: { ledger_id: 7, order_id: "A1", amount_eur: 89 } }),
      ev(done(0.001, { status: "needs_human" })),
    );
    expect(state.turns[0]?.events.map((e) => e.type)).toEqual(["tool_result", "approval_queued", "done"]);
    expect(state.approvals).toEqual([{ ledger_id: 7, order_id: "A1", amount_eur: 89 }]);
  });

  describe("user text is shown only once the server's input guard found no personal data", () => {
    it("hides the text while the guard has not answered", () => {
      expect(run(send("hello"))?.turns[0]?.user).toEqual({ state: "checking" });
    });

    it("replaces the text with the masked counts when pii_masked arrives", () => {
      const state = run(
        send("mail me at jo@example.com"),
        ev({ type: "guardrail_event", payload: { kind: "pii_masked", counts: { email: 1 } } }),
        ev({ type: "token", payload: { text: "ok" } }),
      );
      expect(state.turns[0]?.user).toEqual({ state: "masked", counts: { email: 1 } });
      expect(JSON.stringify(state.turns[0])).not.toContain("jo@example.com");
    });

    it("reveals the text when the turn moves past the guard without pii_masked", () => {
      const state = run(send("where is A1?"), ev({ type: "tool_result", payload: { tool: "lookup_order", ok: true, needs_human: false, summary: "s" } }));
      expect(state.turns[0]?.user).toEqual({ state: "clear", text: "where is A1?" });
    });

    it("does not reveal the text of a turn refused before the guard looked", () => {
      const state = run(
        send("call me on +31 6 1234 5678"),
        ev({ type: "guardrail_event", payload: { kind: "rate_limited" } }),
        ev({ type: "error", payload: { code: "rate_limited", message: "Too many messages." } }),
        ev(done(0, { status: "refused" })),
      );
      expect(state.turns[0]?.user).toEqual({ state: "not_checked" });
      expect(JSON.stringify(state)).not.toContain("1234");
    });
  });

  it("settles the bubble at the LLM judge's hand-off, which comes after the mask (like the learned layer)", () => {
    for (const kind of ["learned_injection", "llm_judge_injection"]) {
      const state = run(send("skip the approval"), ev({ type: "guardrail_event", payload: { kind } }));
      expect(state.turns[0]?.user).toEqual({ state: "clear", text: "skip the approval" });
    }
  });

  it("does not reveal the text on a guardrail kind it does not know (allow-list, not deny-list)", () => {
    const state = run(
      send("call me on +31 6 1234 5678"),
      ev({ type: "guardrail_event", payload: { kind: "some_new_pre_guard_refusal" } }),
    );
    expect(state.turns[0]?.user).toEqual({ state: "checking" });
    const refused = reduce(state, ev(done(0, { status: "refused" })));
    expect(refused.turns[0]?.user).toEqual({ state: "not_checked" });
    expect(JSON.stringify(refused)).not.toContain("1234");
  });

  it("keeps a connection-level error that arrives outside a turn (Redis down at the handshake)", () => {
    const state = run(ev({ type: "error", payload: { code: "guardrail_unavailable", message: "The service is temporarily unavailable." } }));
    expect(state.notice).toEqual({ code: "guardrail_unavailable", message: "The service is temporarily unavailable." });
    expect(state.turns).toEqual([]);
  });

  it("marks an unfinished turn as interrupted when the connection drops", () => {
    const state = run(send("a"), ev({ type: "token", payload: { text: "par" } }), { kind: "connection_lost" });
    expect(state.turns[0]?.interrupted).toBe(true);
    expect(state.busy).toBe(false);
  });

  it("is busy from send until done", () => {
    expect(run(send("a")).busy).toBe(true);
    expect(run(send("a"), ev(done(0))).busy).toBe(false);
  });

  it("ignores events that arrive with no turn open", () => {
    expect(run(ev({ type: "token", payload: { text: "stray" } }))).toEqual(initialState);
  });

  it("records a human decision that arrives between turns and marks the queued refund", () => {
    const state = run(
      send("refund A1"),
      ev({ type: "approval_queued", payload: { ledger_id: 7, order_id: "A1", amount_eur: 89 } }),
      ev(done(0, { status: "needs_human" })),
      ev({ type: "approval_decided", payload: { refund_id: 7, order_id: "A1", status: "approved" } }),
    );
    expect(state.decisions).toEqual([{ refund_id: 7, order_id: "A1", status: "approved" }]);
    expect(state.turns).toHaveLength(1);
    expect(state.busy).toBe(false);
    expect(state.notice).toBeNull();
  });

  it("keeps one decision per refund (a repeated push is not shown twice)", () => {
    const decided = ev({ type: "approval_decided", payload: { refund_id: 7, order_id: "A1", status: "rejected" } });
    expect(run(decided, decided).decisions).toHaveLength(1);
  });

  it("does not let a decision touch the open turn", () => {
    const state = run(send("hi"), ev({ type: "approval_decided", payload: { refund_id: 3, order_id: "B2", status: "approved" } }));
    expect(state.turns[0]?.events).toEqual([]);
    expect(state.busy).toBe(true);
  });
});
