import { expect, test } from "@playwright/test";
import { ADMIN_URL, API_URL, approvalToken, approverToken, pendingRefundIds, queueRefund, redeem, replies, queue, sendAndWait, timeline } from "./support";

// The approver works on the admin side only: the api's own port (nginx does not proxy the approver routes) and the
// approver page (npm run admin, 127.0.0.1:5183). Approving needs the approver's own token (SA-03) plus the single-use
// code from the approver's mailbox. The decision reaches the customer's chat live (approval_decided).
test.describe("refund with human approval", () => {
  test("a refund over the cap waits for approval; the admin redeems it; the chat shows the result", async ({ page, request }) => {
    test.setTimeout(240_000); // on a database that was not reset, queueRefund may step over orders that already have a refund
    const { orderId, ledgerId } = await queueRefund(page);

    // 1. Customer side: queued, not approved.
    await expect(queue(page)).toContainText(`Ledger #${ledgerId}`);
    await expect(queue(page)).toContainText("waiting for an approver");
    await expect(timeline(page).getByText("Refund sent for approval")).toBeVisible();
    await expect(timeline(page).getByText(/request_refund: order \d+ refund pending approval/)).toBeVisible();
    await expect(replies(page).last()).toContainText("needs the approval of a colleague");
    await expect(replies(page).last()).toContainText("not approved yet");
    expect(await pendingRefundIds(request)).toContain(ledgerId);

    // 2. Approver side: a wrong bearer is refused, the real code approves once, a second redeem is refused.
    const token = approvalToken(ledgerId);
    const wrong = await request.post(`${API_URL}/api/v1/approvals/redeem`, { headers: { authorization: "Bearer not-the-admin" }, data: { token } });
    expect(wrong.status()).toBe(401);
    const first = await redeem(request, token);
    expect(first.status()).toBe(200);
    expect(await first.json()).toMatchObject({ status: "approved" });
    expect((await redeem(request, token)).status()).toBe(409);
    expect(await pendingRefundIds(request)).not.toContain(ledgerId);

    // 3. The chat hears it live: a notice in the thread, and the queue item turns "approved".
    await expect(page.getByTestId("decision-notice")).toContainText(`approved the refund for order ${orderId}`);
    await expect(page.getByTestId("approval-item")).toHaveAttribute("data-status", "approved");

    // 4. The same request now finds the refund already approved (the tool row in the inspector reads the ledger
    // status), and nothing new is queued. The reply states that status: recorded, not merely "requested".
    await sendAndWait(page, `I would like a refund for order ${orderId}, please.`);
    await expect(timeline(page).getByText(`request_refund: order ${orderId} refund already exists (approved)`)).toBeVisible();
    await expect(replies(page).last()).toContainText(`A refund for order ${orderId} over`);
    await expect(replies(page).last()).toContainText("was already recorded earlier");
    await expect(queue(page).getByRole("listitem")).toHaveCount(1);
  });

  test("the approver page shows the queued refund and rejects it; the chat hears it live", async ({ page, browser }) => {
    test.setTimeout(240_000);
    const { orderId, ledgerId } = await queueRefund(page);
    const admin = await browser.newPage({ baseURL: ADMIN_URL });
    try {
      await admin.goto("/admin.html");
      await admin.getByLabel("Approver token").fill(approverToken());
      await admin.getByRole("button", { name: "Load" }).click();
      const row = admin.getByTestId(`pending-${ledgerId}`);
      await expect(row).toContainText(orderId);
      await row.getByRole("button", { name: "Reject" }).click();
      await expect(admin.getByRole("status")).toContainText(`Refund #${ledgerId} rejected`);
      await expect(admin.getByTestId(`pending-${ledgerId}`)).toHaveCount(0);
    } finally {
      await admin.close();
    }
    await expect(page.getByTestId("decision-notice")).toContainText(`rejected`);
    await expect(page.getByTestId("approval-item")).toHaveAttribute("data-status", "rejected");
  });
});
