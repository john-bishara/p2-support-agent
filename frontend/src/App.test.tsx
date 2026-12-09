import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { App } from "./App";
import type { Api } from "./lib/api";
import type { SocketLike } from "./lib/wsClient";

class FakeSocket implements SocketLike {
  readyState = 0;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onclose: ((e: { code: number; reason: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) {}
  send(d: string) {
    this.sent.push(d);
  }
  close() {
    this.readyState = 3;
  }
}

function fakeApi(): Api {
  return {
    health: vi.fn(),
    customers: vi.fn().mockResolvedValue([
      { customer_id: "C001", tier: "gold", order_ids: ["A1001"] },
      { customer_id: "C002", tier: "standard", order_ids: [] },
    ]),
    login: vi.fn().mockResolvedValue({ session_id: "sess1", jwt: "h.p.s", expires_in: 3600 }),
    refresh: vi.fn(),
    simulateWhatsApp: vi.fn(),
  };
}

describe("App", () => {
  it("logs in as the picked synthetic customer, streams a turn and updates the inspector", async () => {
    const user = userEvent.setup();
    const sockets: FakeSocket[] = [];
    const api = fakeApi();
    render(<App api={api} createSocket={(url) => (sockets.push(new FakeSocket(url)), sockets.at(-1)!)} location={{ protocol: "http:", host: "127.0.0.1:5182" }} />);

    const picker = await screen.findByRole("combobox", { name: /synthetic customer/i });
    await user.selectOptions(picker, "C002");
    await user.click(screen.getByRole("button", { name: /start session/i }));
    expect(api.login).toHaveBeenCalledWith("C002");

    const ws = sockets.at(-1)!;
    expect(ws.url).toBe("ws://127.0.0.1:5182/ws/v1/chat/sess1");
    ws.readyState = 1;
    ws.onopen?.();
    expect(ws.sent).toEqual([JSON.stringify({ token: "h.p.s" })]);
    act(() => ws.onmessage?.({ data: JSON.stringify({ type: "ready", payload: { expires_at: 2_000_000_000 } }) }));

    await user.type(await screen.findByRole("textbox", { name: /message/i }), "What is the return window?{Enter}");
    expect(ws.sent).toEqual([JSON.stringify({ token: "h.p.s" }), JSON.stringify({ text: "What is the return window?" })]);

    const frames = [
      { type: "cache_hit", payload: { kind: "policy", faq_id: "returns", score: 0.98 } },
      { type: "token", payload: { text: "30 days." } },
      { type: "done", payload: { status: "answered", cost_usd: 0.0004, cache_hit: true, source: "cache" } },
    ];
    for (const f of frames) ws.onmessage?.({ data: JSON.stringify(f) });

    expect(await screen.findByTestId("assistant-bubble")).toHaveTextContent("30 days.");
    expect(screen.getByTestId("running-cost")).toHaveTextContent("$0.000400");
  });

  it("labels the customers and the WhatsApp tab as simulated", async () => {
    render(<App api={fakeApi()} createSocket={(url) => new FakeSocket(url)} location={{ protocol: "http:", host: "x" }} />);
    expect(await screen.findByText(/synthetic customers/i)).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /whatsapp \(simulated\)/i })).toBeInTheDocument();
  });

  it("calls the customers and orders synthetic, but not the costs (live mode spends real money)", async () => {
    render(<App api={fakeApi()} createSocket={(url) => new FakeSocket(url)} location={{ protocol: "http:", host: "x" }} />);
    const note = await screen.findByText(/customers and orders are synthetic/i);
    expect(note).not.toHaveTextContent(/cost/i);
  });

  it("explains a disabled demo login", async () => {
    const api = fakeApi();
    vi.mocked(api.customers).mockRejectedValue(new Error("Demo login is off on the server. Set P2V2_DEMO_LOGIN=1"));
    render(<App api={api} createSocket={(url) => new FakeSocket(url)} location={{ protocol: "http:", host: "x" }} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("P2V2_DEMO_LOGIN=1");
  });

  describe("states of the customer list", () => {
    const renderWith = (api: Api) => render(<App api={api} createSocket={(url) => new FakeSocket(url)} location={{ protocol: "http:", host: "x" }} />);

    it("says it is loading while the list is on its way, and nothing can start yet", () => {
      const api = fakeApi();
      vi.mocked(api.customers).mockReturnValue(new Promise(() => {}));
      renderWith(api);
      expect(screen.getByText(/loading synthetic customers/i)).toBeInTheDocument();
      expect(screen.getByRole("combobox", { name: /synthetic customer/i })).toBeDisabled();
      expect(screen.getByRole("button", { name: /start session/i })).toBeDisabled();
    });

    it("explains an empty database and how to fill it", async () => {
      const api = fakeApi();
      vi.mocked(api.customers).mockResolvedValue([]);
      renderWith(api);
      expect(await screen.findByText(/no synthetic customers in the database yet/i)).toHaveTextContent("support_v2.db.seed");
      expect(screen.getByRole("button", { name: /start session/i })).toBeDisabled();
    });

    it("says what to do when the list could not load", async () => {
      const api = fakeApi();
      vi.mocked(api.customers).mockRejectedValue(new Error("/api/v1/sessions/demo/customers: the api is unreachable."));
      renderWith(api);
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent("the api is unreachable");
      expect(alert).toHaveTextContent(/fix that, then reload this page/i);
      expect(screen.queryByText(/loading synthetic customers/i)).toBeNull();
    });
  });

  it("moves between the channel tabs with the arrow keys; only the selected tab is in the tab order", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi()} createSocket={(url) => new FakeSocket(url)} location={{ protocol: "http:", host: "x" }} />);
    const web = screen.getByRole("tab", { name: "Web chat" });
    const wa = screen.getByRole("tab", { name: /whatsapp/i });
    expect(web).toHaveAttribute("tabindex", "0");
    expect(wa).toHaveAttribute("tabindex", "-1");
    web.focus();
    await user.keyboard("{ArrowRight}");
    expect(wa).toHaveAttribute("aria-selected", "true");
    expect(wa).toHaveFocus();
    await user.keyboard("{ArrowRight}"); // wraps around
    expect(web).toHaveAttribute("aria-selected", "true");
    expect(web).toHaveFocus();
    await user.keyboard("{End}");
    expect(wa).toHaveFocus();
    await user.keyboard("{Home}");
    expect(web).toHaveFocus();
  });

  it("has a banner, a main landmark and a skip link to the inspector", async () => {
    render(<App api={fakeApi()} createSocket={(url) => new FakeSocket(url)} location={{ protocol: "http:", host: "x" }} />);
    expect(screen.getByRole("banner")).toHaveTextContent("Support agent inspector");
    expect(screen.getByRole("main")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /skip to the inspector/i })).toHaveAttribute("href", "#inspector");
    expect(screen.getByRole("region", { name: "Inspector" })).toHaveAttribute("id", "inspector");
    await screen.findByText(/synthetic customers \(simulated data\)/i);
  });
});
