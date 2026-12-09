import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { ChatEvent } from "../lib/events";
import { initialState, reduce, type ChatAction, type ChatState } from "../lib/reducer";
import { InspectorPanel } from "./InspectorPanel";

const ev = (event: ChatEvent): ChatAction => ({ kind: "event", event });
const state = (...actions: ChatAction[]): ChatState => actions.reduce(reduce, initialState);
const CLAUDE = "anthropic claude-haiku-5-5";
const OFFLINE = "offline template (no model)";
const done = (cost: number, status = "answered", source = CLAUDE): ChatEvent => ({ type: "done", payload: { status, cost_usd: cost, cache_hit: false, source } });
const turn = (event: ChatEvent): ChatAction[] => [{ kind: "user_sent", text: "q" }, ev(event)];

describe("InspectorPanel", () => {
  it("shows the running USD cost as the sum of done.cost_usd", () => {
    render(<InspectorPanel chat={state({ kind: "user_sent", text: "a" }, ev(done(0.0012)), { kind: "user_sent", text: "b" }, ev(done(0.0003)))} />);
    expect(screen.getByTestId("running-cost")).toHaveTextContent("$0.001500");
  });

  describe("labels the cost by the turns' real source, never as synthetic", () => {
    it("says real Claude spend when any turn came from the live model", () => {
      render(<InspectorPanel chat={state(...turn(done(0, "answered", OFFLINE)), ...turn(done(0.0021)))} />);
      const cost = screen.getByTestId("running-cost");
      expect(cost).toHaveTextContent(/real claude api spend/i);
      expect(cost).not.toHaveTextContent(/synthetic/i);
    });

    it("says no model cost when every turn was offline, cached or from the knowledge base", () => {
      const sources = [OFFLINE, "knowledge base (verified quote)", "policy cache (verified FAQ answer)", "guardrail"];
      render(<InspectorPanel chat={state(...sources.flatMap((s) => turn(done(0, "answered", s))))} />);
      const cost = screen.getByTestId("running-cost");
      expect(cost).toHaveTextContent(/no model calls/i);
      expect(cost).not.toHaveTextContent(/synthetic/i);
    });

    it("says nothing about the source before the first turn", () => {
      render(<InspectorPanel chat={initialState} />);
      expect(screen.getByTestId("running-cost")).toHaveTextContent(/no turns yet/i);
    });
  });

  it("lists guardrail events, PII masking counts, cache hits and tool calls per turn", () => {
    render(
      <InspectorPanel
        chat={state(
          { kind: "user_sent", text: "x" },
          ev({ type: "guardrail_event", payload: { kind: "pii_masked", counts: { EMAIL: 1, PHONE: 2 } } }),
          ev({ type: "guardrail_event", payload: { kind: "injection_suspected" } }),
          ev({ type: "cache_hit", payload: { kind: "policy", faq_id: "returns-window", score: 0.9612 } }),
          ev({ type: "tool_result", payload: { tool: "lookup_order", ok: true, needs_human: false, summary: "lookup_order: order A1 is shipped" } }),
          ev(done(0.0001)),
        )}
      />,
    );
    const turn = screen.getByRole("region", { name: /turn 1/i });
    expect(within(turn).getByText(/1 email, 2 phone/)).toBeInTheDocument();
    expect(within(turn).getByText("injection_suspected")).toBeInTheDocument();
    expect(within(turn).getByText(/returns-window/)).toBeInTheDocument();
    expect(within(turn).getByText(/0\.961/)).toBeInTheDocument();
    expect(within(turn).getByText("lookup_order")).toBeInTheDocument();
    expect(within(turn).getByText("lookup_order: order A1 is shipped")).toBeInTheDocument();
  });

  it("shows a learned-layer flag (its score stays on the server)", () => {
    render(
      <InspectorPanel
        chat={state(
          { kind: "user_sent", text: "x" },
          ev({ type: "guardrail_event", payload: { kind: "learned_injection" } }),
          ev(done(0, "needs_human")),
        )}
      />,
    );
    const turn = screen.getByRole("region", { name: /turn 1/i });
    expect(within(turn).getByText("Prompt injection suspected (learned layer)")).toBeInTheDocument();
    expect(within(turn).queryByText(/score/)).toBeNull();
  });

  it("lists queued approvals with order and amount, never a token", () => {
    render(
      <InspectorPanel
        chat={state({ kind: "user_sent", text: "refund" }, ev({ type: "approval_queued", payload: { ledger_id: 42, order_id: "A1009", amount_eur: 89 } }), ev(done(0, "needs_human")))}
      />,
    );
    const queue = screen.getByRole("region", { name: /approval queue/i });
    expect(within(queue).getByText("A1009")).toBeInTheDocument();
    expect(within(queue).getByText(/€89\.00/)).toBeInTheDocument();
    expect(within(queue).getByText(/#42/)).toBeInTheDocument();
  });

  it("survives a guardrail kind named like an Object prototype key", () => {
    render(<InspectorPanel chat={state({ kind: "user_sent", text: "x" }, ev({ type: "guardrail_event", payload: { kind: "__proto__" } }))} />);
    expect(screen.getByText("__proto__")).toBeInTheDocument();
    expect(screen.getByText(/guardrail refused the turn/i)).toBeInTheDocument();
  });

  it("invites a first message when there is nothing yet", () => {
    render(<InspectorPanel chat={initialState} />);
    expect(screen.getByText(/send a message/i)).toBeInTheDocument();
  });

  it("names each event's kind in words, so the rail colour is never the only signal", () => {
    render(
      <InspectorPanel
        chat={state(
          { kind: "user_sent", text: "q" },
          ev({ type: "guardrail_event", payload: { kind: "pii_masked", counts: { EMAIL: 1 } } }),
          ev({ type: "tool_result", payload: { tool: "lookup_order", ok: true, needs_human: false, summary: "lookup_order: order A1 is shipped" } }),
          ev({ type: "token", payload: { text: "Order A1 is shipped." } }),
          ev(done(0, "answered", OFFLINE)),
        )}
      />,
    );
    const rows = within(screen.getByRole("region", { name: /turn 1/i })).getAllByRole("listitem");
    expect(rows.map((r) => r.querySelector(".rail__kind")?.textContent)).toEqual(["Guardrail", "Tool", "Result", "Stream"]);
  });
});
