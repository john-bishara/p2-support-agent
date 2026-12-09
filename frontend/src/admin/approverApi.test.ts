import { describe, expect, it, vi } from "vitest";
import { ApproverApiError, makeApproverApi } from "./approverApi";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("approverApi", () => {
  it("sends the approver's token as a bearer and the approval code in the body, never in the URL", async () => {
    const fetchImpl = vi.fn(async () => json(200, { status: "approved", refund_id: 7 }));
    const api = makeApproverApi({ fetchImpl });
    await api.redeem("approver-jwt", "code-from-mailbox");
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/approvals/redeem");
    expect(url).not.toContain("code-from-mailbox");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer approver-jwt");
    expect(JSON.parse(String(init.body))).toEqual({ token: "code-from-mailbox" });
  });

  it("retries a GET after a 5xx with backoff, never a POST", async () => {
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(json(503, { detail: "busy" }))
      .mockResolvedValueOnce(json(200, []));
    const api = makeApproverApi({ fetchImpl, sleep: async () => {} });
    expect(await api.listPending("t")).toEqual([]);
    expect(fetchImpl).toHaveBeenCalledTimes(2);

    const post = vi.fn(async () => json(503, { detail: "busy" }));
    await expect(makeApproverApi({ fetchImpl: post, sleep: async () => {} }).reject("t", 1)).rejects.toBeInstanceOf(
      ApproverApiError,
    );
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("explains a 401 as an approver-token problem and a 409 or 410 as the code's state", async () => {
    const api = (status: number) => makeApproverApi({ fetchImpl: async () => json(status, { detail: "x" }), sleep: async () => {} });
    await expect(api(401).listPending("t")).rejects.toThrow(/approver token/i);
    await expect(api(409).redeem("t", "c")).rejects.toThrow(/already used/i);
    await expect(api(410).redeem("t", "c")).rejects.toThrow(/expired/i);
  });
});
