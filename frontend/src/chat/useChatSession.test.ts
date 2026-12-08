import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Api, DemoSession } from "../lib/api";
import type { SocketLike } from "../lib/wsClient";
import { useChatSession } from "./useChatSession";

class FakeSocket implements SocketLike {
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onclose: ((e: { code: number; reason: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) {}
  send() {}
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

    expect(sockets.map((s) => s.url)).toEqual(["ws://h/ws/v1/chat/new?token=j2"]);
  });
});
