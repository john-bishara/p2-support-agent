import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ChatSocket, chatUrl, type SocketLike, type SocketStatus } from "./wsClient";

class FakeSocket implements SocketLike {
  static all: FakeSocket[] = [];
  readyState = 0;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onclose: ((e: { code: number; reason: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) {
    FakeSocket.all.push(this);
  }
  send(data: string) {
    this.sent.push(data);
  }
  close() {
    this.readyState = 3;
  }
  /** The transport opens and the server accepts the token frame (`ready`). */
  open() {
    this.connectOnly();
    this.ready();
  }
  connectOnly() {
    this.readyState = 1;
    this.onopen?.();
  }
  ready(expiresAt = 2_000_000_000) {
    this.message(JSON.stringify({ type: "ready", payload: { expires_at: expiresAt } }));
  }
  message(data: unknown) {
    this.onmessage?.({ data });
  }
  drop(code: number, reason = "") {
    this.readyState = 3;
    this.onclose?.({ code, reason });
  }
}

const last = () => FakeSocket.all.at(-1)!;

function makeSocket(overrides: Partial<ConstructorParameters<typeof ChatSocket>[0]> = {}) {
  const statuses: { status: SocketStatus; message?: string }[] = [];
  const events: unknown[] = [];
  const lost = vi.fn();
  const socket = new ChatSocket({
    url: "ws://host/ws/v1/chat/s1",
    token: "JWT",
    createSocket: (url) => new FakeSocket(url),
    onEvent: (e) => events.push(e),
    onStatus: (status, message) => statuses.push({ status, message }),
    onConnectionLost: lost,
    random: () => 0.5,
    ...overrides,
  });
  return { socket, statuses, events, lost };
}

beforeEach(() => {
  FakeSocket.all = [];
  vi.useFakeTimers();
});
afterEach(() => vi.useRealTimers());

describe("chatUrl", () => {
  it("never carries the JWT and follows the page's scheme", () => {
    expect(chatUrl({ protocol: "https:", host: "demo.test" }, "s/1")).toBe("wss://demo.test/ws/v1/chat/s%2F1");
    expect(chatUrl({ protocol: "http:", host: "127.0.0.1:5182" }, "s1")).toBe("ws://127.0.0.1:5182/ws/v1/chat/s1");
  });
});

describe("ChatSocket", () => {
  it("connects, parses server frames and drops unknown ones", () => {
    const { socket, events, statuses } = makeSocket();
    socket.connect();
    last().open();
    last().message(JSON.stringify({ type: "token", payload: { text: "hi" } }));
    last().message(JSON.stringify({ type: "mystery", payload: {} }));
    expect(events).toEqual([{ type: "token", payload: { text: "hi" } }]);
    expect(statuses.map((s) => s.status)).toEqual(["connecting", "open"]);
  });

  it("sends {text} frames only while open", () => {
    const { socket } = makeSocket();
    socket.connect();
    expect(socket.send("early")).toBe(false);
    last().open();
    expect(socket.send("hello")).toBe(true);
    expect(last().sent).toEqual([JSON.stringify({ token: "JWT" }), JSON.stringify({ text: "hello" })]);
  });

  it.each([
    [4401, /token.*(invalid|expired)/i],
    [4403, /another customer|not valid for this session/i],
  ])("stops on close code %i with a clear message and no reconnect", (code, message) => {
    const { socket, statuses } = makeSocket();
    socket.connect();
    last().open();
    last().drop(code);
    vi.advanceTimersByTime(120_000);
    expect(FakeSocket.all).toHaveLength(1);
    const final = statuses.at(-1)!;
    expect(final.status).toBe("failed");
    expect(final.message).toMatch(message);
  });

  it("reconnects with growing backoff after an unexpected close", () => {
    const { socket, statuses } = makeSocket({ baseDelayMs: 500, maxDelayMs: 8000 });
    socket.connect();
    last().drop(1006);
    expect(statuses.at(-1)?.status).toBe("reconnecting");
    vi.advanceTimersByTime(499);
    expect(FakeSocket.all).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeSocket.all).toHaveLength(2);
    last().drop(1006);
    vi.advanceTimersByTime(999);
    expect(FakeSocket.all).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(FakeSocket.all).toHaveLength(3);
  });

  it("does not reset the backoff on a message alone (1011 after an error event must not hot-loop)", () => {
    const { socket } = makeSocket({ baseDelayMs: 500 });
    socket.connect();
    for (let i = 0; i < 3; i++) {
      last().open();
      last().message(JSON.stringify({ type: "error", payload: { code: "guardrail_unavailable", message: "down" } }));
      last().drop(1011);
      vi.advanceTimersByTime(500 * 2 ** i);
    }
    expect(FakeSocket.all).toHaveLength(4);
    last().drop(1011);
    vi.advanceTimersByTime(500 * 2 ** 3 - 1);
    expect(FakeSocket.all).toHaveLength(4);
  });

  it("resets the backoff once a connection stayed open", () => {
    const { socket } = makeSocket({ baseDelayMs: 500, stableAfterMs: 5000 });
    socket.connect();
    last().drop(1006);
    vi.advanceTimersByTime(500);
    last().drop(1006);
    vi.advanceTimersByTime(1000);
    last().open();
    vi.advanceTimersByTime(5000);
    last().drop(1006);
    vi.advanceTimersByTime(500);
    expect(FakeSocket.all).toHaveLength(4);
  });

  it("gives up after maxAttempts with a message", () => {
    const { socket, statuses } = makeSocket({ baseDelayMs: 10, maxAttempts: 2 });
    socket.connect();
    last().drop(1006);
    vi.advanceTimersByTime(10);
    last().drop(1006);
    vi.advanceTimersByTime(20);
    last().drop(1006);
    vi.advanceTimersByTime(10_000);
    expect(FakeSocket.all).toHaveLength(3);
    expect(statuses.at(-1)).toEqual({ status: "failed", message: expect.stringMatching(/connection lost/i) });
  });

  it("reports a lost connection so an open turn can be marked interrupted", () => {
    const { socket, lost } = makeSocket();
    socket.connect();
    last().open();
    last().drop(1006);
    expect(lost).toHaveBeenCalledTimes(1);
  });

  it("close() stops reconnecting", () => {
    const { socket, statuses } = makeSocket();
    socket.connect();
    last().open();
    socket.close();
    last().drop(1000);
    vi.advanceTimersByTime(60_000);
    expect(FakeSocket.all).toHaveLength(1);
    expect(statuses.at(-1)?.status).toBe("closed");
  });

  it("falls back to the browser WebSocket when createSocket is passed as undefined", () => {
    vi.stubGlobal("WebSocket", FakeSocket);
    const { socket } = makeSocket({ createSocket: undefined });
    socket.connect();
    expect(FakeSocket.all).toHaveLength(1);
    expect(last().url).toBe("ws://host/ws/v1/chat/s1");
    vi.unstubAllGlobals();
  });

  it("sends the token as the first frame and reports open only after the server's ready", () => {
    const readies: number[] = [];
    const { socket, statuses } = makeSocket({ onReady: (at) => readies.push(at) });
    socket.connect();
    last().connectOnly();
    expect(last().sent).toEqual([JSON.stringify({ token: "JWT" })]);
    expect(statuses.map((s) => s.status)).toEqual(["connecting"]);
    expect(socket.send("too early")).toBe(false); // the server has not judged the token yet
    last().ready(1234);
    expect(statuses.map((s) => s.status)).toEqual(["connecting", "open"]);
    expect(readies).toEqual([1234]);
    expect(socket.send("now")).toBe(true);
  });

  it("reauth sends a newer token on the open socket and uses it for the next reconnect", () => {
    const { socket } = makeSocket({ baseDelayMs: 10 });
    socket.connect();
    last().open();
    socket.reauth("JWT2");
    expect(last().sent.at(-1)).toBe(JSON.stringify({ token: "JWT2" }));
    last().drop(1006);
    vi.advanceTimersByTime(20);
    last().connectOnly();
    expect(last().sent).toEqual([JSON.stringify({ token: "JWT2" })]);
    expect(FakeSocket.all.every((s) => !s.url.includes("JWT"))).toBe(true);
  });
});
