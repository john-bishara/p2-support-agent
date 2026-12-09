import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApproverApp } from "./ApproverApp";
import type { ApproverApi } from "./approverApi";

const pending = [
  { id: 7, order_id: "1004", amount_cents: 8900, created_at: "2026-12-08T10:00:00+00:00", expires_at: "2026-12-08T10:15:00+00:00", prior_rejected_refund_ids: [3] },
];

function fakeApi(over: Partial<ApproverApi> = {}): ApproverApi {
  return {
    listPending: vi.fn(async () => pending),
    listReview: vi.fn(async () => [{ id: 5, order_id: "1001", amount_cents: 4000, created_at: "2026-12-08T09:00:00+00:00" }]),
    redeem: vi.fn(async () => ({ status: "approved", refund_id: 7 })),
    reject: vi.fn(async () => ({ status: "rejected", refund_id: 7 })),
    markReviewed: vi.fn(async () => ({ status: "reviewed", refund_id: 5 })),
    ...over,
  };
}

async function signIn(api: ApproverApi) {
  const user = userEvent.setup();
  render(<ApproverApp api={api} />);
  await user.type(screen.getByLabelText("Approver token"), "approver-jwt");
  await user.click(screen.getByRole("button", { name: "Load" }));
  return user;
}

describe("ApproverApp", () => {
  it("lists pending refunds with their context: amount, expiry and earlier rejections on the order", async () => {
    const api = fakeApi();
    await signIn(api);
    const row = await screen.findByTestId("pending-7");
    expect(row).toHaveTextContent("1004");
    expect(row).toHaveTextContent("EUR 89.00");
    expect(row).toHaveTextContent(/rejected before: #3/i);
    expect(api.listPending).toHaveBeenCalledWith("approver-jwt");
  });

  it("approves with the code from the approver's mailbox and shows the result", async () => {
    const api = fakeApi();
    const user = await signIn(api);
    const row = await screen.findByTestId("pending-7");
    await user.type(within(row).getByLabelText("Approval code for refund 7"), "code-xyz");
    await user.click(within(row).getByRole("button", { name: "Approve" }));
    expect(api.redeem).toHaveBeenCalledWith("approver-jwt", "code-xyz");
    expect(await screen.findByRole("status")).toHaveTextContent(/refund #7 approved/i);
  });

  it("rejects without a code", async () => {
    const api = fakeApi();
    const user = await signIn(api);
    await user.click(within(await screen.findByTestId("pending-7")).getByRole("button", { name: "Reject" }));
    expect(api.reject).toHaveBeenCalledWith("approver-jwt", 7);
    expect(await screen.findByRole("status")).toHaveTextContent(/refund #7 rejected/i);
  });

  it("shows auto-approved refunds for review and marks one reviewed", async () => {
    const api = fakeApi();
    const user = await signIn(api);
    const row = await screen.findByTestId("review-5");
    await user.click(within(row).getByRole("button", { name: "Mark reviewed" }));
    expect(api.markReviewed).toHaveBeenCalledWith("approver-jwt", 5);
  });

  it("shows the api's error and keeps the token out of the page", async () => {
    const api = fakeApi({ listPending: vi.fn(async () => Promise.reject(new Error("Approver token refused."))) });
    await signIn(api);
    expect(await screen.findByRole("alert")).toHaveTextContent("Approver token refused.");
    expect(document.body.textContent).not.toContain("approver-jwt");
    expect(screen.getByLabelText("Approver token")).toHaveAttribute("type", "password");
  });
});
