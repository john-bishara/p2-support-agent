import { describe, expect, it, vi } from "vitest";
import { ApiError, DEMO_OFF_MESSAGE, makeApi } from "./api";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

function setup(...responses: (Response | Error)[]) {
  const fetchImpl = vi.fn<typeof fetch>();
  for (const r of responses) {
    if (r instanceof Error) fetchImpl.mockRejectedValueOnce(r);
    else fetchImpl.mockResolvedValueOnce(r);
  }
  const sleep = vi.fn(async () => undefined);
  return { api: makeApi({ fetchImpl, sleep }), fetchImpl, sleep };
}

describe("api", () => {
  it("lists demo customers", async () => {
    const { api } = setup(json(200, [{ customer_id: "C001", tier: "gold", order_ids: ["A1"] }]));
    expect(await api.customers()).toEqual([{ customer_id: "C001", tier: "gold", order_ids: ["A1"] }]);
  });

  it("retries a GET with backoff on a network error or a 5xx, then succeeds", async () => {
    const { api, fetchImpl, sleep } = setup(new TypeError("network"), json(503, {}), json(200, []));
    expect(await api.customers()).toEqual([]);
    expect(fetchImpl).toHaveBeenCalledTimes(3);
    expect(sleep.mock.calls.map((c) => (c as unknown[])[0])).toEqual([300, 600]);
  });

  it("never retries a POST (a simulated WhatsApp turn is not idempotent)", async () => {
    const { api, fetchImpl } = setup(json(503, { detail: "busy" }));
    await expect(api.simulateWhatsApp("C001", "hi")).rejects.toBeInstanceOf(ApiError);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("turns a 404 from the demo customer list into the 'demo login is off' message", async () => {
    const { api } = setup(json(404, { detail: "not found" }));
    await expect(api.customers()).rejects.toThrow(DEMO_OFF_MESSAGE);
    expect(DEMO_OFF_MESSAGE).toContain("P2V2_DEMO_LOGIN=1");
  });

  it("shows the server's reason for other 404s (unknown customer is not 'demo off')", async () => {
    const { api } = setup(json(404, { detail: "unknown demo customer" }));
    await expect(api.login("C999")).rejects.toThrow(/unknown demo customer/);
  });

  it("wraps a body that is not JSON in an ApiError", async () => {
    const { api } = setup(new Response("<html>oops</html>", { status: 200 }));
    const err = await api.login("C001").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as Error).message).toMatch(/not json/i);
  });

  it("posts the login body as JSON and returns the session", async () => {
    const { api, fetchImpl } = setup(json(200, { session_id: "s1", jwt: "a.b.c", expires_in: 3600 }));
    expect(await api.login("C002")).toEqual({ session_id: "s1", jwt: "a.b.c", expires_in: 3600 });
    const [url, init] = fetchImpl.mock.calls[0]!;
    expect(url).toBe("/api/v1/sessions/demo");
    expect(init?.method).toBe("POST");
    expect(init?.body).toBe(JSON.stringify({ customer_id: "C002" }));
  });

  it("rejects a response of the wrong shape", async () => {
    const { api } = setup(json(200, { session_id: 1 }));
    await expect(api.login("C001")).rejects.toThrow(/unexpected response/i);
  });

  it("aborts a request that takes longer than its timeout", async () => {
    vi.useFakeTimers();
    const fetchImpl = vi.fn<typeof fetch>(
      (_url, init) =>
        new Promise((_resolve, reject) => init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")))),
    );
    const api = makeApi({ fetchImpl, sleep: async () => undefined, getRetries: 0 });
    const pending = expect(api.health()).rejects.toThrow(/timed out/i);
    await vi.advanceTimersByTimeAsync(10_000);
    await pending;
    vi.useRealTimers();
  });
});
