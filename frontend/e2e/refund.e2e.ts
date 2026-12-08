import { expect, test } from "@playwright/test";
import { API_URL, approvalToken, pendingRefundIds, queueRefund, redeem, replies, queue, sendAndWait, timeline } from "./support";

// There is no approval page in the inspector: the admin redeems the token with POST /api/v1/approvals/redeem on the
// api's own port (nginx does not proxy the admin routes). The test plays the admin through that API.
test.describe("refund with human approval", () => {
  test("a refund over the cap waits for approval; the admin redeems it; the chat shows the result", async ({ page, request }) => {
    test.setTimeout(240_000); // on a database that was not reset, queueRefund may step over orders that already have a refund
    const { orderId, ledgerId } = await queueRefund(page);

    // 1. Customer side: queued, not approved.
    await expect(queue(page)).toContainText(`Ledger #${ledgerId}`);
    await expect(queue(page)).toContainText("waiting for an admin");
    await expect(timeline(page).getByText("Refund sent for approval")).toBeVisible();
    await expect(timeline(page).getByText(/request_refund: order \d+ refund pending approval/)).toBeVisible();
    await expect(replies(page).last()).toContainText("needs the approval of a colleague");
    await expect(replies(page).last()).toContainText("not approved yet");
    expect(await pendingRefundIds(request)).toContain(ledgerId);

    // 2. Admin side: a wrong bearer is refused, the real token approves once, a second redeem is refused.
    const token = approvalToken(ledgerId);
    const wrong = await request.post(`${API_URL}/api/v1/approvals/redeem`, { headers: { authorization: "Bearer not-the-admin" }, data: { token } });
    expect(wrong.status()).toBe(401);
    const first = await redeem(request, token);
    expect(first.status()).toBe(200);
    expect(await first.json()).toMatchObject({ status: "approved" });
    expect((await redeem(request, token)).status()).toBe(409);
    expect(await pendingRefundIds(request)).not.toContain(ledgerId);

    // 3. Back in the chat: the same request now finds the refund already approved (the tool row in the inspector
    // reads the ledger status), and nothing new is queued. The chat has no live "approved" push (see the report).
    await sendAndWait(page, `I would like a refund for order ${orderId}, please.`);
    await expect(timeline(page).getByText(`request_refund: order ${orderId} refund already exists (approved)`)).toBeVisible();
    await expect(replies(page).last()).toContainText(`A refund for order ${orderId} was already requested earlier`);
    await expect(queue(page).getByRole("listitem")).toHaveCount(1);
  });
});
