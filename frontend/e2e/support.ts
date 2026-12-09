/**
 * Shared helpers for the e2e specs: reading the synthetic data, driving the chat, and the admin side of an approval.
 * Selectors are roles, labels and the visible text of the UI (plus the three data-testids the app already has).
 */
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { expect, type APIRequestContext, type Page } from "@playwright/test";

export const API_URL = process.env.E2E_API_URL ?? "http://127.0.0.1:8022";
/** The approver page (admin side only; playwright.config.ts starts it with `npm run admin`). */
export const ADMIN_URL = process.env.E2E_ADMIN_URL ?? "http://127.0.0.1:5183";
const OUTBOX_DIR = process.env.E2E_OUTBOX_DIR ?? "";
const REPO = path.resolve(import.meta.dirname, "..", "..");
/** The approver's own mailbox (plaintext tokens, SA-03): E2E_MAILBOX_DIR, else the outbox's `mailbox` folder. */
const MAILBOX_DIR = process.env.E2E_MAILBOX_DIR ?? (OUTBOX_DIR ? path.join(OUTBOX_DIR, "mailbox") : "");
const APPROVER_TOKEN_FILE = process.env.E2E_APPROVER_TOKEN_FILE ?? path.join(REPO, "data", "e2e", "approver_token");

/** A named approver's token (SA-03): E2E_APPROVER_TOKEN, else the file ci/serve_api.py writes. */
export function approverToken(): string {
  const token = process.env.E2E_APPROVER_TOKEN ?? (existsSync(APPROVER_TOKEN_FILE) ? readFileSync(APPROVER_TOKEN_FILE, "utf-8").trim() : "");
  if (!token) throw new Error("set E2E_APPROVER_TOKEN (python -m support_v2.core.approver_auth issue <id>) or run ci/serve_api.py");
  return token;
}

type FixtureOrder = { order_id: string; status: string; total_eur: number; customer: { email: string } };

/** Same derivation as backend/src/support_v2/db/seed.py (customer_id_for). */
const customerIdFor = (email: string) => "c-" + createHash("sha256").update(email).digest("hex").slice(0, 10);

function fixtureOrders(): FixtureOrder[] {
  return JSON.parse(readFileSync(path.join(REPO, "fixtures", "orders.json"), "utf-8")) as FixtureOrder[];
}

export function ownerOf(orderId: string): string {
  const order = fixtureOrders().find((o) => o.order_id === orderId);
  if (!order) throw new Error(`order ${orderId} is not in fixtures/orders.json`);
  return customerIdFor(order.customer.email);
}

/** Delivered orders over the EUR 50 cap: a refund request on any of them waits for a human. */
export function refundCandidates(): { orderId: string; customerId: string }[] {
  return fixtureOrders()
    .filter((o) => o.status === "delivered" && o.total_eur > 50)
    .map((o) => ({ orderId: o.order_id, customerId: customerIdFor(o.customer.email) }));
}

export const chatPanel = (page: Page) => page.getByRole("tabpanel", { name: "Web chat" });
export const inspector = (page: Page) => page.getByRole("region", { name: "Inspector" });
export const queue = (page: Page) => page.getByRole("region", { name: "Approval queue" });
export const timeline = (page: Page) => page.getByRole("region", { name: "Turn timeline" });
export const replies = (page: Page) => page.getByTestId("assistant-bubble");

/** Open the app and wait until the customer list (from the api) has loaded. */
export async function openApp(page: Page): Promise<void> {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Support agent inspector" })).toBeVisible();
  await expect(page.getByLabel("Synthetic customer").locator("option").first()).toBeAttached();
}

/** Pick a synthetic customer, start a session and wait for the server's `ready` ("Connected"). */
export async function startSession(page: Page, customerId: string): Promise<void> {
  await page.getByLabel("Synthetic customer").selectOption(customerId);
  await page.getByRole("button", { name: /Start (new )?session/ }).click();
  await expect(chatPanel(page).getByRole("status")).toContainText("Connected");
  await expect(chatPanel(page).getByRole("status")).toContainText(customerId);
}

/** Send one message and wait for the turn to finish (the inspector's "Finished: ..." row) or fail. */
export async function sendAndWait(page: Page, text: string): Promise<void> {
  const before = await timeline(page).getByText(/^Finished: /).count();
  await chatPanel(page).getByLabel("Message").fill(text);
  await chatPanel(page).getByRole("button", { name: "Send" }).click();
  await expect(timeline(page).getByText(/^Finished: /)).toHaveCount(before + 1);
}

/**
 * Ask for a refund on a fresh order, trying the candidates in turn: an order that already has a refund (an earlier run
 * on a database that was not reset) is simply skipped. Returns the order, its customer and the ledger id.
 */
export async function queueRefund(page: Page, skip: string[] = []): Promise<{ orderId: string; customerId: string; ledgerId: number }> {
  // The picker lists only the first 50 customers (the api's limit); an order of anyone else cannot be driven from the UI.
  const listed = new Set(((await (await page.request.get("/api/v1/sessions/demo/customers")).json()) as { customer_id: string }[]).map((c) => c.customer_id));
  for (const { orderId, customerId } of refundCandidates()) {
    if (skip.includes(orderId) || !listed.has(customerId)) continue;
    await openApp(page);
    await startSession(page, customerId);
    await sendAndWait(page, `I would like a refund for order ${orderId}, please.`);
    const item = queue(page).getByRole("listitem").filter({ hasText: orderId });
    if (await item.count()) {
      const text = (await item.first().textContent()) ?? "";
      const ledger = /Ledger #(\d+)/.exec(text);
      if (!ledger?.[1]) throw new Error(`no ledger id in the approval row: ${text}`);
      return { orderId, customerId, ledgerId: Number(ledger[1]) };
    }
  }
  throw new Error("no order is left that can queue a refund: reset the database (docker compose down -v) and retry");
}

// ---- the admin side: the approval token, then the admin API on the api's own port ----

/** The approver's simulated e-mail (the mailbox letter holds the token; the outbox only its hash): E2E_MAILBOX_DIR /
 * E2E_OUTBOX_DIR if set (CI), else read from the compose api container. */
export function approvalToken(ledgerId: number): string {
  let raw: string;
  if (MAILBOX_DIR) {
    const file = path.join(MAILBOX_DIR, `${ledgerId}.json`);
    if (!existsSync(file)) throw new Error(`no mailbox letter ${file}`);
    raw = readFileSync(file, "utf-8");
  } else {
    raw = execFileSync(
      "docker",
      ["compose", "-f", path.join(REPO, "docker-compose.yml"), "exec", "-T", "api", "cat", `/repo/data/approval_outbox/mailbox/${ledgerId}.json`],
      { encoding: "utf-8", timeout: 30_000 },
    );
  }
  const token = (JSON.parse(raw) as { token?: unknown }).token;
  if (typeof token !== "string") throw new Error("the mailbox letter has no token");
  return token;
}

const adminHeaders = () => ({ authorization: `Bearer ${approverToken()}` });

export const redeem = (request: APIRequestContext, token: string) =>
  request.post(`${API_URL}/api/v1/approvals/redeem`, { headers: adminHeaders(), data: { token } });

export async function pendingRefundIds(request: APIRequestContext): Promise<number[]> {
  const res = await request.get(`${API_URL}/api/v1/approvals`, { headers: adminHeaders() });
  expect(res.status()).toBe(200);
  return ((await res.json()) as { id: number }[]).map((r) => r.id);
}
