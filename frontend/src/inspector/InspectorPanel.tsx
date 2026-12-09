import type { ChatEvent } from "../lib/events";
import { costNote, formatCounts, formatEur, formatUsd } from "../lib/format";
import { totalCostUsd, type ChatState, type Turn } from "../lib/reducer";

type Rail = "guard" | "cache" | "tool" | "approval" | "error" | "done";

/** The written name of each kind: the rail's colour is never the only signal. */
const KIND_LABEL: Record<Rail | "stream", string> = {
  guard: "Guardrail",
  cache: "Cache",
  tool: "Tool",
  approval: "Approval",
  error: "Error",
  done: "Result",
  stream: "Stream",
};

type Row = { key: string; rail: Rail; title: string; code?: string; detail?: string };

const GUARD_TITLES: Record<string, string> = {
  pii_masked: "Personal data masked",
  injection_suspected: "Prompt injection suspected",
  learned_injection: "Prompt injection suspected (learned layer)",
  llm_judge_injection: "Prompt injection suspected (LLM judge)",
  cache_unavailable: "Cache unavailable",
  tool_limit: "Tool call limit reached",
  evidence_failed: "Reply not backed by tool data",
};

function guardRow(p: Extract<ChatEvent, { type: "guardrail_event" }>["payload"], key: string): Row {
  const detail = p.counts ? formatCounts(p.counts) : p.limit !== undefined ? `limit ${p.limit}` : p.missing?.join(", ");
  const title = Object.hasOwn(GUARD_TITLES, p.kind) ? GUARD_TITLES[p.kind] : "Guardrail refused the turn";
  return { key, rail: "guard", title: title ?? "Guardrail refused the turn", code: p.kind, detail };
}

function toRow(event: ChatEvent, i: number): Row | null {
  const key = `${event.type}-${i}`;
  switch (event.type) {
    case "token":
      return null; // summarised once per turn
    case "guardrail_event":
      return guardRow(event.payload, key);
    case "cache_hit":
      return { key, rail: "cache", title: "Cache hit", code: event.payload.faq_id, detail: `${event.payload.kind} answer, similarity ${event.payload.score.toFixed(3)}` };
    case "tool_result": {
      const p = event.payload;
      const flags = [p.ok ? "ok" : "failed", p.needs_human ? "needs a person" : null].filter(Boolean).join(", ");
      return { key, rail: "tool", title: `Tool call (${flags})`, code: p.tool, detail: p.summary };
    }
    case "approval_queued":
      return { key, rail: "approval", title: "Refund sent for approval", code: event.payload.order_id, detail: formatEur(event.payload.amount_eur) };
    case "error":
      return { key, rail: "error", title: event.payload.message, code: event.payload.code };
    case "done":
      return { key, rail: "done", title: `Finished: ${event.payload.status.replace("_", " ")}`, code: event.payload.source || undefined, detail: formatUsd(event.payload.cost_usd) };
    case "approval_decided":
      return null; // never part of a turn: shown in the approval queue and the chat
  }
}

function TurnLog({ turn }: { turn: Turn }) {
  const rows = turn.events.map(toRow).filter((r): r is Row => r !== null);
  const chunks = turn.events.filter((e) => e.type === "token").length;
  return (
    <section className="turn" aria-label={`Turn ${turn.id}`}>
      <h3 className="turn__title">
        Turn {turn.id}
        {!turn.done && !turn.interrupted && <span className="turn__live">running</span>}
        {turn.interrupted && <span className="turn__live turn__live--off">interrupted</span>}
      </h3>
      <ol className="rail">
        {rows.map((r) => (
          <li key={r.key} className={`rail__row rail__row--${r.rail}`}>
            <span className="rail__kind">{KIND_LABEL[r.rail]}</span>
            <span className="rail__title">{r.title}</span>
            {r.code && <code className="rail__code">{r.code}</code>}
            {r.detail && <span className="rail__detail">{r.detail}</span>}
          </li>
        ))}
        {chunks > 0 && (
          <li className="rail__row rail__row--stream">
            <span className="rail__kind">{KIND_LABEL.stream}</span>
            <span className="rail__title">Reply streamed</span>
            <span className="rail__detail">
              {chunks} chunks, {turn.assistantText.length} characters (masked by the server)
            </span>
          </li>
        )}
      </ol>
    </section>
  );
}

export function InspectorPanel({ chat }: { chat: ChatState }) {
  const finished = chat.turns.filter((t) => t.done);
  const hits = finished.filter((t) => t.cacheHit).length;
  return (
    <div className="inspector">
      <dl className="meters">
        <div className="meter" data-testid="running-cost">
          <dt>Running cost</dt>
          <dd>{formatUsd(totalCostUsd(chat))}</dd>
          <dd className="meter__note">{costNote(finished.map((t) => t.done?.source ?? ""))}</dd>
        </div>
        <div className="meter">
          <dt>Turns</dt>
          <dd>{finished.length}</dd>
        </div>
        <div className="meter">
          <dt>Cache hits</dt>
          <dd>{hits}</dd>
        </div>
      </dl>

      <section className="queue" aria-label="Approval queue">
        <h2>Approval queue</h2>
        {chat.approvals.length === 0 ? (
          <p className="empty">No refunds waiting. Refunds over €50 or older than 14 days queue here for a person.</p>
        ) : (
          <ul className="queue__list">
            {chat.approvals.map((a) => {
              const decided = chat.decisions.find((d) => d.refund_id === a.ledger_id);
              return (
                <li key={a.ledger_id} className="queue__item" data-testid="approval-item" data-status={decided?.status ?? "pending"}>
                  <code>{a.order_id}</code>
                  <span className="queue__amount">{formatEur(a.amount_eur)}</span>
                  <span className="muted">
                    {decided
                      ? `Ledger #${a.ledger_id}, ${decided.status} by a person`
                      : `Ledger #${a.ledger_id}, waiting for an approver (token sent to the approver's mailbox)`}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <section className="timeline" aria-label="Turn timeline">
        <h2>What the agent did</h2>
        {chat.turns.length === 0 ? (
          <p className="empty">Send a message to see guardrails, cache hits, tool calls and cost for each turn.</p>
        ) : (
          [...chat.turns].reverse().map((t) => <TurnLog key={t.id} turn={t} />)
        )}
      </section>
    </div>
  );
}
