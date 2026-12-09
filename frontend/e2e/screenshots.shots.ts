/**
 * Writes docs/v2/screenshots/{chat,inspector,approval,whatsapp}.png from the running stack.
 * Run: npm run e2e:screenshots (the same stack and E2E_* variables as the tests).
 * All content is synthetic: customers and orders come from fixtures/orders.json, the model is the offline template,
 * the WhatsApp channel is simulated, and no token or admin value is on screen.
 */
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { chatPanel, openApp, ownerOf, queueRefund, sendAndWait, startSession, timeline } from "./support";

const OUT = path.resolve(import.meta.dirname, "..", "..", "docs", "v2", "screenshots");
const shot = (page: Page, name: string) => page.screenshot({ path: path.join(OUT, `${name}.png`), animations: "disabled" });

test.describe.configure({ mode: "serial" });

test("chat and inspector: a policy question and an order-status question", async ({ page }) => {
  await openApp(page);
  await startSession(page, ownerOf("1001"));
  await sendAndWait(page, "What is your return policy?");
  await sendAndWait(page, "Where is my order 1001?");
  await expect(timeline(page).getByText("lookup_order", { exact: true })).toBeVisible();
  await page.locator(".pane--chat").screenshot({ path: path.join(OUT, "chat.png"), animations: "disabled" });
  await shot(page, "inspector");
});

test("approval: a refund over the cap waits in the queue", async ({ page }) => {
  await queueRefund(page);
  await expect(page.getByRole("region", { name: "Approval queue" })).toContainText("waiting for an approver");
  await shot(page, "approval");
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
