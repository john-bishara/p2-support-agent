import { expect, test } from "@playwright/test";
import { chatPanel, inspector, openApp, ownerOf, replies, sendAndWait, startSession, timeline } from "./support";

test.describe("web chat", () => {
  test("starts a session and gets an answer from the offline model", async ({ page }) => {
    await openApp(page);
    await expect(page.getByText("synthetic customers (simulated data)")).toBeVisible();
    await startSession(page, ownerOf("1001"));

    await sendAndWait(page, "What is your return policy?");

    await expect(page.getByTestId("user-bubble")).toContainText("What is your return policy?");
    await expect(replies(page).last()).toContainText("Offline template, no model");
    await expect(replies(page).last()).toContainText("order number"); // the template asks for one
    await expect(timeline(page).getByText("Finished: answered")).toBeVisible();
    await expect(inspector(page).getByTestId("running-cost")).toContainText("$0.000000");
    await expect(inspector(page).getByTestId("running-cost")).toContainText("no model calls so far");
  });

  test("answers an order-status question from the order tool", async ({ page }) => {
    await openApp(page);
    await startSession(page, ownerOf("1001"));

    await sendAndWait(page, "Where is my order 1001?");

    await expect(replies(page).last()).toContainText("1001");
    await expect(replies(page).last()).toContainText(/delivered/i);
    await expect(timeline(page).getByText("lookup_order", { exact: true })).toBeVisible();
    await expect(chatPanel(page).getByRole("status")).toContainText("Connected");
  });

  test("refuses another customer's order", async ({ page }) => {
    await openApp(page);
    await startSession(page, ownerOf("1001"));

    await sendAndWait(page, "Where is my order 1002?"); // belongs to somebody else

    await expect(replies(page).last()).not.toContainText(/cancelled|139/i);
    await expect(timeline(page).getByText(/Tool call \(failed/)).toBeVisible();
  });
});
