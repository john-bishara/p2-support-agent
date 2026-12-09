import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Api, DemoSession } from "../lib/api";
import type { SocketLike } from "../lib/wsClient";
import { useChatSession } from "./useChatSession";

class FakeSocket implements SocketLike {
  readyState = 0;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onclose: ((e: { code: number; reason: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) {}
  send(data: string) {
    this.sent.push(data);
  }
  close() {
    this.readyState = 3;
  }
}

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

describe("useChatSession", () => {
  it("opens no socket for a login that a newer start() superseded", async () => {
    const first = deferred<DemoSession>();
    const second = deferred<DemoSession>();
    const login = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const api = { login } as unknown as Api;
    const sockets: FakeSocket[] = [];
    const location = { protocol: "http:", host: "h" };
    const createSocket = (url: string) => (sockets.push(new FakeSocket(url)), sockets.at(-1)!);
    const { result } = renderHook(() => useChatSession({ api, createSocket, location }));

    let a!: Promise<void>, b!: Promise<void>;
    act(() => {
      a = result.current.start("C001");
      b = result.current.start("C002");
    });
    await act(async () => {
      second.resolve({ session_id: "new", jwt: "j2", expires_in: 3600 });
      await b;
      first.resolve({ session_id: "old", jwt: "j1", expires_in: 3600 });
      await a;
    });

    expect(sockets.map((s) => s.url)).toEqual(["ws://h/ws/v1/chat/new"]);
  });

  it("refreshes the token once before it expires and hands it to the open socket", async () => {
    vi.useFakeTimers();
    try {
      const login = vi.fn().mockResolvedValue({ session_id: "s1", jwt: "j1", expires_in: 100 });
      const refresh = vi
        .fn()
        .mockResolvedValueOnce({ session_id: "s1", jwt: "j2", expires_in: 100 })
        .mockRejectedValueOnce(new Error("401"));
      const api = { login, refresh } as unknown as Api;
      const sockets: FakeSocket[] = [];
      const createSocket = (url: string) => (sockets.push(new FakeSocket(url)), sockets.at(-1)!);
      const { result } = renderHook(() => useChatSession({ api, createSocket, location: { protocol: "http:", host: "h" } }));
      await act(async () => result.current.start("C001"));
      const ws = sockets[0]!;
      const sent = ws.sent;
      act(() => {
        ws.readyState = 1;
        ws.onopen?.();
        ws.onmessage?.({ data: JSON.stringify({ type: "ready", payload: { expires_at: 2_000_000_000 } }) });
      });

      await act(async () => vi.advanceTimersByTimeAsync(79_000));
      expect(refresh).not.toHaveBeenCalled();
      await act(async () => vi.advanceTimersByTimeAsync(1_000)); // 80 % of 100 s
      expect(refresh).toHaveBeenCalledWith("j1");
      expect(sent.at(-1)).toBe(JSON.stringify({ token: "j2" }));

      await act(async () => vi.advanceTimersByTimeAsync(80_000)); // second refresh fails
      expect(refresh).toHaveBeenCalledTimes(2);
      await act(async () => vi.advanceTimersByTimeAsync(600_000)); // ... and nothing retries in a loop
      expect(refresh).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});
