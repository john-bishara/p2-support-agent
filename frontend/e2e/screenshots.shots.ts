/**
 * Writes docs/v2/screenshots/*.png from the running stack:
 *   chat, inspector, approval, whatsapp   the README set (1440 x 900)
 *   approver                              the approver page with the refunds waiting in the database
 *   mobile-chat, mobile-approver          375 px wide, full page
 *   listing-1200x627, listing-1600x1200   the Upwork / LinkedIn listing images
 * Run: npm run e2e:screenshots (the same stack and E2E_* variables as the tests).
 * All content is synthetic: customers and orders come from fixtures/orders.json, the model is the offline template,
 * the WhatsApp channel is simulated, and no token or admin value is on screen (the token field is a password field).
 * Every frame shows a "synthetic" label: the title band on full-page shots, the picker hint on the cropped chat.
 */
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { ADMIN_URL, approverToken, chatPanel, openApp, ownerOf, queueRefund, sendAndWait, startSession, timeline } from "./support";

const OUT = path.resolve(import.meta.dirname, "..", "..", "docs", "v2", "screenshots");
const shot = (page: Page, name: string, fullPage = false) =>
  page.screenshot({ path: path.join(OUT, `${name}.png`), animations: "disabled", caret: "hide", fullPage });

test.describe.configure({ mode: "serial" });

test("chat and inspector: a policy question and an order-status question", async ({ page }) => {
  await openApp(page);
  await startSession(page, ownerOf("1001"));
  await sendAndWait(page, "What is your return policy?");
  await sendAndWait(page, "Where is my order 1001?");
  await expect(timeline(page).getByText("lookup_order", { exact: true })).toBeVisible();
  await expect(page.locator(".pane--chat")).toContainText("synthetic customers");
  await page.locator(".pane--chat").screenshot({ path: path.join(OUT, "chat.png"), animations: "disabled", caret: "hide" });
  await shot(page, "inspector");

  await page.setViewportSize({ width: 375, height: 812 });
  await shot(page, "mobile-chat", true);
});

test("approval: a refund over the cap waits in the queue (also the listing images)", async ({ page }) => {
  await queueRefund(page);
  await expect(page.getByRole("region", { name: "Approval queue" })).toContainText("waiting for an approver");
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur()); // no focus ring in the picture
  await shot(page, "approval");

  await page.setViewportSize({ width: 1200, height: 627 });
  await shot(page, "listing-1200x627");
  await page.setViewportSize({ width: 1600, height: 1200 });
  await shot(page, "listing-1600x1200");
});

test("approver page: the refunds waiting for a decision", async ({ browser }) => {
  for (const [name, viewport, full] of [
    ["approver", { width: 1440, height: 900 }, false],
    ["mobile-approver", { width: 375, height: 812 }, true],
  ] as const) {
    const context = await browser.newContext({ baseURL: ADMIN_URL, viewport, deviceScaleFactor: 1 });
    const admin = await context.newPage();
    try {
      await admin.goto("/admin.html");
      await admin.getByLabel("Approver token").fill(approverToken());
      await admin.getByRole("button", { name: "Load" }).click();
      await expect(admin.getByRole("heading", { name: "Waiting for a decision" })).toBeVisible();
      await admin.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
      await shot(admin, name, full);
    } finally {
      await context.close();
    }
  }
});

test("whatsapp: the simulated tab", async ({ page }) => {
  await openApp(page);
  await page.getByLabel("Synthetic customer").selectOption(ownerOf("1001"));
  await page.getByRole("tab", { name: "WhatsApp (simulated)" }).click();
  const panel = page.getByRole("tabpanel", { name: "WhatsApp (simulated)" });
  await panel.getByLabel("WhatsApp message").fill("Where is my order 1001?");
  await panel.getByRole("button", { name: "Send" }).click();
  await expect(panel).toContainText(/Webhook event #\d+/);
  await expect(chatPanel(page)).toBeHidden();
  await shot(page, "whatsapp");
});
