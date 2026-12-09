import { expect, test } from "@playwright/test";
import { openApp, ownerOf } from "./support";

test("simulated WhatsApp tab: a message goes to the webhook and the stored reply comes back", async ({ page }) => {
  await openApp(page);
  await page.getByLabel("Synthetic customer").selectOption(ownerOf("1001"));
  await page.getByRole("tab", { name: "WhatsApp (simulated)" }).click();

  const panel = page.getByRole("tabpanel", { name: "WhatsApp (simulated)" });
  await expect(panel.getByRole("heading", { name: "WhatsApp (simulated)" })).toBeVisible();
  await expect(panel).toContainText("Nothing is sent to WhatsApp");

  await panel.getByLabel("WhatsApp message").fill("Where is my order 1001?");
  await panel.getByRole("button", { name: "Send" }).click();

  const exchange = panel.getByRole("list", { name: "Simulated WhatsApp conversation" });
  await expect(exchange).toContainText("Message sent to the webhook (your text is not echoed).");
  await expect(exchange).toContainText(/Webhook event #\d+, status: /);
  await expect(exchange).toContainText("1001");
  await expect(panel.getByRole("alert")).toHaveCount(0);

  // The web chat tab is untouched by WhatsApp turns.
  await page.getByRole("tab", { name: "Web chat" }).click();
  await expect(page.getByTestId("user-bubble")).toHaveCount(0);
});
