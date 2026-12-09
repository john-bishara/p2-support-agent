/**
 * One pure reducer feeds both panels: the chat bubbles (left) and the inspector timeline (right).
 *
 * Privacy rule: the server never echoes the user's text, it only reports `pii_masked` counts. So a user bubble shows
 * the typed text only after the turn moved past the server's input guard WITHOUT a `pii_masked` event; with one, it
 * shows the masked kinds and counts; a turn refused before the guard looked (rate limit, budget, length, outage)
 * never shows the text. Raw text of a masked or refused turn is dropped from the state.
 * "Moved past the guard" is an allow-list: only events the server emits AFTER masking reveal the text; an unknown
 * guardrail kind keeps the bubble hidden until `done` says the turn was answered.
 */
import type { ApprovalPayload, CacheHitPayload, ChatEvent, DecisionPayload, DonePayload, ErrorPayload } from "./events";

export type UserView =
  | { state: "checking" }
  | { state: "clear"; text: string }
  | { state: "masked"; counts: Record<string, number> }
  | { state: "not_checked" };

export type Turn = {
  id: number;
  user: UserView;
  assistantText: string;
  cacheHit: CacheHitPayload | null;
  events: ChatEvent[];
  error: ErrorPayload | null;
  done: DonePayload | null;
  interrupted: boolean;
};

export type ChatState = {
  turns: Turn[];
  approvals: ApprovalPayload[];
  /** Human decisions pushed live for this session's queued refunds, one per refund. */
  decisions: DecisionPayload[];
  busy: boolean;
  /** Typed text of the open turn, held until the input guard has answered. Never rendered directly. */
  pendingText: string | null;
  /** An `error` outside any turn, e.g. Redis down at the handshake (then the server closes 1011). */
  notice: ErrorPayload | null;
};

export type ChatAction =
  | { kind: "user_sent"; text: string }
  | { kind: "event"; event: ChatEvent }
  | { kind: "connection_lost" }
  | { kind: "reset" };

export const initialState: ChatState = { turns: [], approvals: [], decisions: [], busy: false, pendingText: null, notice: null };

/** Guardrail kinds that refuse a turn before the input guard masks anything. */
export const PRE_GUARD_REFUSALS: ReadonlySet<string> = new Set([
  "input_too_long",
  "rate_limited",
  "token_budget",
  "guardrail_unavailable",
]);

/** Guardrail kinds the server emits only after the input guard masked the text (graph.py). */
export const POST_GUARD_KINDS: ReadonlySet<string> = new Set([
  "injection_suspected",
  "learned_injection",
  "llm_judge_injection",
  "cache_unavailable",
  "tool_limit",
  "evidence_failed",
]);

/** `done` statuses that mean the turn ran past the input guard. */
const PASSED_STATUSES: ReadonlySet<string> = new Set(["answered", "needs_human"]);

export function totalCostUsd(state: ChatState): number {
  return state.turns.reduce((sum, t) => sum + (t.done?.cost_usd ?? 0), 0);
}

export function reduce(state: ChatState, action: ChatAction): ChatState {
  switch (action.kind) {
    case "user_sent":
      return { ...state, busy: true, pendingText: action.text, notice: null, turns: [...state.turns, newTurn(state.turns.length + 1)] };
    case "event":
      return onEvent(state, action.event);
    case "connection_lost":
      return closeOpenTurn(state, (t) => ({ ...t, interrupted: true, user: settle(t.user, null) }));
    case "reset":
      return initialState;
  }
}

function newTurn(id: number): Turn {
  return {
    id,
    user: { state: "checking" },
    assistantText: "",
    cacheHit: null,
    events: [],
    error: null,
    done: null,
    interrupted: false,
  };
}

function openTurn(state: ChatState): Turn | null {
  const last = state.turns.at(-1);
  return last && !last.done && !last.interrupted ? last : null;
}

function closeOpenTurn(state: ChatState, update: (t: Turn) => Turn): ChatState {
  const turn = openTurn(state);
  if (!turn) return { ...state, busy: false, pendingText: null };
  return { ...state, busy: false, pendingText: null, turns: [...state.turns.slice(0, -1), update(turn)] };
}

/** A still-checking bubble becomes `clear` (if text is given) or `not_checked`. */
function settle(user: UserView, text: string | null): UserView {
  if (user.state !== "checking") return user;
  return text === null ? { state: "not_checked" } : { state: "clear", text };
}

function userAfter(turn: Turn, event: ChatEvent, pending: string | null): UserView {
  switch (event.type) {
    case "guardrail_event": {
      const kind = event.payload.kind;
      if (kind === "pii_masked") return { state: "masked", counts: event.payload.counts ?? {} };
      if (POST_GUARD_KINDS.has(kind)) return settle(turn.user, pending);
      return PRE_GUARD_REFUSALS.has(kind) ? settle(turn.user, null) : turn.user; // unknown: wait for done
    }
    case "error":
      return turn.user; // decided by a guardrail_event or by done
    case "done":
      return settle(turn.user, PASSED_STATUSES.has(event.payload.status) ? pending : null);
    default: // token, cache_hit, tool_result, approval_queued: all after the guard
      return settle(turn.user, pending);
  }
}

function onEvent(state: ChatState, event: ChatEvent): ChatState {
  if (event.type === "approval_decided") {
    // Arrives whenever a person decides, not as part of a turn: it never touches the open turn.
    const others = state.decisions.filter((d) => d.refund_id !== event.payload.refund_id);
    return { ...state, decisions: [...others, event.payload] };
  }
  const turn = openTurn(state);
  if (!turn) return event.type === "error" ? { ...state, notice: event.payload } : state;
  const next: Turn = { ...turn, events: [...turn.events, event], user: userAfter(turn, event, state.pendingText) };
  if (event.type === "token") next.assistantText += event.payload.text;
  if (event.type === "cache_hit") next.cacheHit = event.payload;
  if (event.type === "error") next.error = event.payload;
  if (event.type === "done") next.done = event.payload;
  const approvals = event.type === "approval_queued" ? [...state.approvals, event.payload] : state.approvals;
  const finished = event.type === "done";
  const pendingText = finished || next.user.state !== "checking" ? null : state.pendingText;
  return { ...state, approvals, busy: !finished, pendingText, turns: [...state.turns.slice(0, -1), next] };
}
