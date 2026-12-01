// Plain-language labels for statuses and intents (reviewer vocabulary, not system names).

export type Status = "ready_to_approve" | "needs_human" | "escalated" | "approved" | "rejected";
export type Tone = "ok" | "warn" | "stop" | "done" | "muted";

export const AI_LABEL = "KI-generiert / AI-generated";

export const STATUS: Record<Status, { label: string; tone: Tone }> = {
  ready_to_approve: { label: "Ready to approve", tone: "ok" },
  needs_human: { label: "Needs a human", tone: "warn" },
  escalated: { label: "Escalated to human", tone: "stop" },
  approved: { label: "Approved — in outbox", tone: "done" },
  rejected: { label: "Rejected", tone: "muted" },
};

export const INTENT: Record<string, string> = {
  order_status: "Order status",
  delivery_issue: "Delivery issue",
  return_refund: "Return / refund",
  product_question: "Product question",
  complaint: "Complaint",
  b2b_quote_request: "B2B quote",
  other: "Other",
};

function statusInfo(status: string): { label: string; tone: Tone } | undefined {
  return (STATUS as Record<string, { label: string; tone: Tone }>)[status];
}

export function statusLabel(status: string): string {
  return statusInfo(status)?.label ?? status;
}

export function statusTone(status: string): Tone {
  return statusInfo(status)?.tone ?? "muted";
}

export function intentLabel(intent: string): string {
  return INTENT[intent] ?? intent;
}

export function countBy<T>(items: T[], key: (item: T) => string): Record<string, number> {
  const out: Record<string, number> = {};
  for (const item of items) {
    const k = key(item);
    out[k] = (out[k] ?? 0) + 1;
  }
  return out;
}

export function roleLabel(role: string): string {
  return role === "supervisor" ? "Supervisor (team lead)" : "Agent";
}

export function money(amount: string | number): string {
  const n = typeof amount === "number" ? amount : Number(amount);
  return new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR" }).format(n);
}
