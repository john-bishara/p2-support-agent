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

  describe("states", () => {
    it("before loading: says what to do, and Load waits for a token", () => {
      render(<ApproverApp api={fakeApi()} />);
      expect(screen.getByText(/paste your approver token and choose load/i)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Load" })).toBeDisabled();
      expect(screen.getByRole("banner")).toHaveTextContent(/synthetic/i);
    });

    it("while loading: says so and marks the page busy", async () => {
      let release: (v: typeof pending) => void = () => {};
      const api = fakeApi({ listPending: vi.fn(() => new Promise<typeof pending>((r) => (release = r))) });
      await signIn(api);
      expect(screen.getByText(/loading the refunds/i)).toBeInTheDocument();
      expect(screen.getByRole("main")).toHaveAttribute("aria-busy", "true");
      release(pending);
      expect(await screen.findByTestId("pending-7")).toBeInTheDocument();
      expect(screen.queryByText(/loading the refunds/i)).toBeNull();
      expect(screen.getByRole("main")).toHaveAttribute("aria-busy", "false");
    });

    it("when nothing is waiting: both lists say so", async () => {
      await signIn(fakeApi({ listPending: vi.fn(async () => []), listReview: vi.fn(async () => []) }));
      expect(await screen.findByText(/nothing is waiting/i)).toBeInTheDocument();
      expect(screen.getByText(/nothing to review/i)).toBeInTheDocument();
    });

    it("on an error: the alert replaces the prompt", async () => {
      await signIn(fakeApi({ listPending: vi.fn(async () => Promise.reject(new Error("Approver token refused."))) }));
      await screen.findByRole("alert");
      expect(screen.queryByText(/paste your approver token and choose load/i)).toBeNull();
    });
  });

  it("names each refund in a heading, with the amount and the dates as labelled facts", async () => {
    await signIn(fakeApi());
    const row = await screen.findByTestId("pending-7");
    expect(within(row).getByRole("heading", { name: "Refund #7" })).toBeInTheDocument();
    expect(within(row).getByText("Asked")).toBeInTheDocument();
    expect(within(row).getByText("Code valid until")).toBeInTheDocument();
  });
});
