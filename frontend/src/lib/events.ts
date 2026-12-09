/**
 * The chat WebSocket's server events: `{"type": ..., "payload": ...}`.
 * Shapes match the server (backend/src/support_v2/agent/graph.py, tools.py, refund_reply.py, turn.py).
 * `parseEvent` validates every field it keeps and drops the rest; an unknown type or a bad field gives null.
 */

export type TokenPayload = { text: string };
export type CacheHitPayload = { kind: string; faq_id: string; score: number };
/** `kind` is e.g. pii_masked, injection_suspected, learned_injection, cache_unavailable, tool_limit, evidence_failed,
 * or a refusal code. The learned layer's score stays on the server. */
export type GuardrailPayload = {
  kind: string;
  counts?: Record<string, number>;
  limit?: number;
  missing?: string[];
};
export type ToolResultPayload = { tool: string; ok: boolean; needs_human: boolean; summary: string };
export type ApprovalPayload = { ledger_id: number; order_id: string; amount_eur: number };
export type DonePayload = { status: string; cost_usd: number; cache_hit: boolean; source: string };
export type ErrorPayload = { code: string; message: string };
/** A person approved or rejected this session's queued refund (pushed live, outside any turn; channels/push.py). */
export type DecisionPayload = { refund_id: number; order_id: string; status: "approved" | "rejected" };

export type ChatEvent =
  | { type: "token"; payload: TokenPayload }
  | { type: "cache_hit"; payload: CacheHitPayload }
  | { type: "guardrail_event"; payload: GuardrailPayload }
  | { type: "tool_result"; payload: ToolResultPayload }
  | { type: "approval_queued"; payload: ApprovalPayload }
  | { type: "done"; payload: DonePayload }
  | { type: "error"; payload: ErrorPayload }
  | { type: "approval_decided"; payload: DecisionPayload };

export type EventType = ChatEvent["type"];

type Obj = Record<string, unknown>;

const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const str = (v: unknown): v is string => typeof v === "string";
const num = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const bool = (v: unknown): v is boolean => typeof v === "boolean";

function countsOf(v: unknown): Record<string, number> | undefined | null {
  if (v === undefined) return undefined;
  if (!isObj(v) || !Object.values(v).every(num)) return null;
  return v as Record<string, number>;
}

function guardrail(p: Obj): GuardrailPayload | null {
  if (!str(p.kind)) return null;
  const out: GuardrailPayload = { kind: p.kind };
  const counts = countsOf(p.counts);
  if (counts === null) return null;
  if (counts) out.counts = counts;
  if (num(p.limit)) out.limit = p.limit;
  if (Array.isArray(p.missing) && p.missing.every(str)) out.missing = p.missing;
  return out;
}

const parsers: { [K in EventType]: (p: Obj) => Extract<ChatEvent, { type: K }>["payload"] | null } = {
  token: (p) => (str(p.text) ? { text: p.text } : null),
  cache_hit: (p) => (str(p.kind) && str(p.faq_id) && num(p.score) ? { kind: p.kind, faq_id: p.faq_id, score: p.score } : null),
  guardrail_event: guardrail,
  tool_result: (p) =>
    str(p.tool) && bool(p.ok) && bool(p.needs_human) && str(p.summary)
      ? { tool: p.tool, ok: p.ok, needs_human: p.needs_human, summary: p.summary }
      : null,
  approval_queued: (p) =>
    num(p.ledger_id) && str(p.order_id) && num(p.amount_eur)
      ? { ledger_id: p.ledger_id, order_id: p.order_id, amount_eur: p.amount_eur }
      : null,
  done: (p) =>
    str(p.status) && num(p.cost_usd) && p.cost_usd >= 0 && bool(p.cache_hit) && str(p.source)
      ? { status: p.status, cost_usd: p.cost_usd, cache_hit: p.cache_hit, source: p.source }
      : null,
  error: (p) => (str(p.code) && str(p.message) ? { code: p.code, message: p.message } : null),
  approval_decided: (p) =>
    num(p.refund_id) && str(p.order_id) && (p.status === "approved" || p.status === "rejected")
      ? { refund_id: p.refund_id, order_id: p.order_id, status: p.status }
      : null,
};

export const EVENT_TYPES: ReadonlySet<EventType> = new Set(Object.keys(parsers) as EventType[]);

const isEventType = (v: unknown): v is EventType => str(v) && (EVENT_TYPES as ReadonlySet<string>).has(v);

export function parseEvent(raw: string): ChatEvent | null {
  let data: unknown;
  try {
    data = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!isObj(data) || !isEventType(data.type) || !isObj(data.payload)) return null;
  const payload = parsers[data.type](data.payload);
  return payload === null ? null : ({ type: data.type, payload } as ChatEvent);
}
