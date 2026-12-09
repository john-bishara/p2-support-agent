import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { ChatEvent } from "../lib/events";
import { initialState, reduce, type ChatAction, type ChatState } from "../lib/reducer";
import { ChatPanel } from "./ChatPanel";

const ev = (event: ChatEvent): ChatAction => ({ kind: "event", event });
const state = (...actions: ChatAction[]): ChatState => actions.reduce(reduce, initialState);
const done: ChatEvent = { type: "done", payload: { status: "answered", cost_usd: 0, cache_hit: false, source: "model" } };

function renderPanel(chat: ChatState, overrides: Partial<Parameters<typeof ChatPanel>[0]> = {}) {
  const onSend = vi.fn();
  const onRestart = vi.fn();
  render(<ChatPanel chat={chat} status="open" statusMessage={undefined} onSend={onSend} onRestart={onRestart} {...overrides} />);
  return { onSend, onRestart };
}

describe("ChatPanel", () => {
  it("streams token events into one assistant bubble", () => {
    renderPanel(
      state(
        { kind: "user_sent", text: "where is A1?" },
        ev({ type: "token", payload: { text: "Order A1 " } }),
        ev({ type: "token", payload: { text: "is shipped." } }),
      ),
    );
    const bubbles = screen.getAllByTestId("assistant-bubble");
    expect(bubbles).toHaveLength(1);
    expect(bubbles[0]).toHaveTextContent("Order A1 is shipped.");
  });

  it("shows a cache badge on a turn answered from the policy cache", () => {
    renderPanel(
      state(
        { kind: "user_sent", text: "return window?" },
        ev({ type: "cache_hit", payload: { kind: "policy", faq_id: "returns", score: 0.97 } }),
        ev({ type: "token", payload: { text: "30 days." } }),
        ev(done),
      ),
    );
    expect(within(screen.getByTestId("assistant-bubble")).getByText(/from cache/i)).toBeInTheDocument();
  });

  it.each([
    ["anthropic claude-haiku-5-5", /answered by claude/i],
    ["offline template (no model)", /offline template, no model/i],
    ["knowledge base (verified quote)", /knowledge base/i],
  ])("shows where a finished answer came from (%s)", (source, label) => {
    renderPanel(
      state(
        { kind: "user_sent", text: "q" },
        ev({ type: "token", payload: { text: "a" } }),
        ev({ type: "done", payload: { status: "answered", cost_usd: 0, cache_hit: false, source } }),
      ),
    );
    expect(screen.getByTestId("assistant-bubble")).toHaveTextContent(label);
  });

  it("renders server text as text, never as HTML", () => {
    const { container } = render(
      <ChatPanel
        chat={state({ kind: "user_sent", text: "x" }, ev({ type: "token", payload: { text: '<img src=x onerror="alert(1)">' } }))}
        status="open"
        statusMessage={undefined}
        onSend={() => undefined}
        onRestart={() => undefined}
      />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByTestId("assistant-bubble")).toHaveTextContent('<img src=x onerror="alert(1)">');
  });

  it("shows masked counts instead of the user's text when the server masked personal data", () => {
    renderPanel(
      state(
        { kind: "user_sent", text: "I am jo@example.com" },
        ev({ type: "guardrail_event", payload: { kind: "pii_masked", counts: { email: 1 } } }),
      ),
    );
    expect(screen.queryByText(/jo@example.com/)).toBeNull();
    expect(screen.getByTestId("user-bubble")).toHaveTextContent(/personal data masked/i);
    expect(screen.getByTestId("user-bubble")).toHaveTextContent(/1 email/);
  });

  it("sends the typed message with Enter and clears the box", async () => {
    const user = userEvent.setup();
    const { onSend } = renderPanel(initialState);
    const box = screen.getByRole("textbox", { name: /message/i });
    await user.type(box, "Where is my order?{Enter}");
    expect(onSend).toHaveBeenCalledWith("Where is my order?");
    expect(box).toHaveValue("");
  });

  it("enables Send only with text, an open socket and no running turn", async () => {
    const user = userEvent.setup();
    const { unmount } = render(<ChatPanel chat={initialState} status="open" statusMessage={undefined} onSend={vi.fn()} onRestart={vi.fn()} />);
    await user.type(screen.getByRole("textbox", { name: /message/i }), "hello");
    expect(screen.getByRole("button", { name: /send/i })).toBeEnabled();
    unmount();

    for (const [chat, status] of [
      [state({ kind: "user_sent", text: "a" }), "open"],
      [initialState, "reconnecting"],
    ] as const) {
      const view = render(<ChatPanel chat={chat} status={status} statusMessage={undefined} onSend={vi.fn()} onRestart={vi.fn()} />);
      await user.type(screen.getByRole("textbox", { name: /message/i }), "hello");
      expect(screen.getByRole("button", { name: /send/i })).toBeDisabled();
      view.unmount();
    }
  });

  it("shows a server error that arrived outside a turn next to the connection status", () => {
    const chat = state(ev({ type: "error", payload: { code: "guardrail_unavailable", message: "The service is temporarily unavailable." } }));
    renderPanel(chat, { status: "reconnecting" });
    expect(screen.getByRole("status")).toHaveTextContent(/temporarily unavailable/i);
  });

  it("says which customer the open chat runs as", () => {
    renderPanel(initialState, { customerId: "c-123" });
    expect(screen.getByText(/chatting as/i)).toHaveTextContent("c-123");
  });

  it("shows a final connection message with a way to start over", async () => {
    const user = userEvent.setup();
    const { onRestart } = renderPanel(initialState, { status: "failed", statusMessage: "Your session token is invalid or expired. Start a new session." });
    expect(screen.getByRole("alert")).toHaveTextContent(/invalid or expired/i);
    await user.click(screen.getByRole("button", { name: /start a new session/i }));
    expect(onRestart).toHaveBeenCalled();
  });

  it("marks an interrupted answer", () => {
    renderPanel(state({ kind: "user_sent", text: "a" }, ev({ type: "token", payload: { text: "par" } }), { kind: "connection_lost" }));
    expect(screen.getByTestId("assistant-bubble")).toHaveTextContent(/interrupted/i);
  });

  it("shows a live notice when a person approves or rejects a queued refund", () => {
    renderPanel(
      state(
        ev({ type: "approval_decided", payload: { refund_id: 7, order_id: "A1", status: "approved" } }),
        ev({ type: "approval_decided", payload: { refund_id: 8, order_id: "B2", status: "rejected" } }),
      ),
    );
    const notices = screen.getAllByTestId("decision-notice");
    expect(notices).toHaveLength(2);
    expect(notices[0]).toHaveTextContent("A1");
    expect(notices[0]).toHaveTextContent(/approved/i);
    expect(notices[0]).toHaveAttribute("data-status", "approved");
    expect(notices[1]).toHaveTextContent(/rejected/i);
  });

  describe("the empty conversation says what to do next", () => {
    it.each([
      ["idle", /pick a synthetic customer above, then start a session/i],
      ["connecting", /connecting to the agent/i],
      ["open", /ask about an order, a refund or the return policy/i],
      ["reconnecting", /reconnecting to the agent/i],
      ["closed", /the session ended/i],
    ] as const)("%s", (status, text) => {
      renderPanel(initialState, { status });
      expect(screen.getByTestId("thread-empty")).toHaveTextContent(text);
    });

    it("failed: no empty-state line, the alert says what happened", () => {
      renderPanel(initialState, { status: "failed", statusMessage: "The api is unreachable." });
      expect(screen.queryByTestId("thread-empty")).toBeNull();
      expect(screen.getByRole("alert")).toHaveTextContent("The api is unreachable.");
    });

    it("goes away with the first message", () => {
      renderPanel(state({ kind: "user_sent", text: "hi" }));
      expect(screen.queryByTestId("thread-empty")).toBeNull();
    });
  });

  it("announces a running answer in words, not only with the animated dots", () => {
    renderPanel(state({ kind: "user_sent", text: "hi" }));
    expect(within(screen.getByTestId("assistant-bubble")).getByText("Agent is answering")).toBeInTheDocument();
  });

  it("keeps the scrolling conversation reachable from the keyboard", () => {
    renderPanel(initialState);
    expect(screen.getByRole("list", { name: "Conversation" })).toHaveAttribute("tabindex", "0");
  });
});

