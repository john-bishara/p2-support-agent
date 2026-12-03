// Thin client for the backend (through the UI's own /api proxy). Every POST is same-origin JSON with a role.
import type { Run } from "./monitoring";

export type Role = "agent" | "supervisor";
export type Flow = "pipeline" | "agent";

export type Fact = { kind: string; value: string; source: string | null; grounded: boolean };
export type ToolResult = { tool: string; args: Record<string, unknown>; result: unknown; note?: string };
export type Action = { type: "refund_request" | "return_label_request"; order_id: string; amount_eur?: number };

export type Draft = {
  id: string;
  label: string;
  reply: string | null;
  actions: Action[];
  raw: string | null;
  tool_results_used: ToolResult[];
  grounding: { ok: boolean; reasons: string[]; facts?: Fact[] };
  guard: { ok: boolean; reasons: string[] };
  required_role?: Role;
};

export type KbCitation = { passage_id: string; doc: string; section: string; quote: string };
export type KbResult = { status: "answered" | "abstained"; answer: string; citations: KbCitation[]; reasons: string[] };

export type Message = {
  id: string;
  channel?: string;
  channel_meta?: { channel: string; sender_verified: boolean } | null;
  kb?: KbResult | null;
  received_at: string;
  language: "de" | "en";
  from_name: string;
  from_email: string;
  subject: string;
  body: string;
  intent: string;
  status: string;
  reasons: string[];
  escalation_reason: string | null;
  draft: Draft | null;
  approval_ids: number[];
  mode: string;
  // Where each AI answer came from ("recorded (...)", "live (Anthropic API, <model>)", "claude-code-cli (<model>)",
  // or "none: <reason>"): per answer, not per app mode (review finding 12).
  ai_source?: { classify?: string; draft?: string };
  flow?: Flow;
  // Agent flow only: the tools the model chose, in order.
  // Intercom only: the write-back of the approved reply as an internal note.
  writeback?: { status: "written" | "failed" | "pending"; error?: string; detail?: string; attempts?: number };
  agent?: { tool_calls: { tool: string; args: Record<string, unknown> }[]; model_steps: number; max_tool_calls: number };
};

export type Approval = {
  id: number;
  message_id: string;
  kind: "refund_request" | "return_label_request";
  payload: { order_id: string; amount_eur?: string };
  required_role: Role;
  status: string;
  decided_by_role: string | null;
};

export type OutboxItem = { file: string; kind: string; [k: string]: unknown };
export type AuditEvent = { id: number; ts: string; event: string; detail: Record<string, unknown> };

export type MonitoringData = {
  runs: Run[];
  channel_events: Record<string, number>;
  cost_note: string;
  latency_note: string;
};

export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

// The session is an HttpOnly cookie set by /api/auth/login; the browser sends it with every same-origin request.
// The UI never sees or stores a role it could change: the API reads the role from the signed cookie.
async function call<T>(path: string, body?: unknown): Promise<T> {
  const init: RequestInit = { cache: "no-store", credentials: "same-origin" };
  if (body !== undefined) {
    init.method = "POST";
    init.headers = { "content-type": "application/json" };
    init.body = JSON.stringify(body);
  }
  const res = await fetch(`/api/${path}`, init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, (data as { detail?: string }).detail ?? `Request failed (${res.status})`);
  return data as T;
}

export type Session = { user: Role; role: Role; read_only?: boolean };

export const api = {
  mode: () => call<{ mode: string; label: string; note: string; flow: Flow; demo_logins: boolean }>("mode"),
  me: () => call<Session>("auth/me"),
  login: (username: Role, password: string) => call<Session>("auth/login", { username, password }),
  logout: () => call<{ ok: boolean }>("auth/logout", {}),
  messages: () => call<{ messages: Message[] }>("messages"),
  ingest: (flow: Flow) => call<{ count: number; messages: Message[] }>("messages/ingest", { source: "fixtures", flow }),
  approvals: () => call<{ approvals: Approval[] }>("approvals"),
  outbox: () => call<{ items: OutboxItem[] }>("outbox"),
  audit: () => call<{ events: AuditEvent[] }>("audit"),
  monitoring: () => call<MonitoringData>("monitoring"),
  approveDraft: (id: string) => call<{ ok: boolean; nothing_sent: boolean }>(`drafts/${id}/approve`, {}),
  retryWriteback: (id: string) => call<{ writeback: Message["writeback"] }>(`drafts/${id}/writeback`, {}),
  rejectDraft: (id: string) => call<{ ok: boolean }>(`drafts/${id}/reject`, { reason: "rejected in review" }),
  approve: (id: number) => call<{ ok: boolean }>(`approvals/${id}/approve`, {}),
  reject: (id: number) => call<{ ok: boolean }>(`approvals/${id}/reject`, { reason: "rejected in review" }),
};
