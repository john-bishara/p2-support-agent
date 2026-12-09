import { useState, type FormEvent, type KeyboardEvent } from "react";
import { formatCounts, sourceLabel } from "../lib/format";
import type { ChatState, Turn, UserView } from "../lib/reducer";
import type { SocketStatus } from "../lib/wsClient";

type Props = {
  chat: ChatState;
  status: SocketStatus;
  statusMessage: string | undefined;
  /** The customer the open session was started for (not the dropdown's current choice). */
  customerId?: string | null;
  onSend: (text: string) => void;
  onRestart: () => void;
};

const MAX_CHARS = 4000; // server MAX_INPUT_CHARS (core/limits.py)

function UserBubble({ view }: { view: UserView }) {
  const body = {
    checking: <span className="muted">Checking your message…</span>,
    clear: view.state === "clear" ? view.text : null,
    masked: view.state === "masked" ? <span className="muted">Personal data masked by the server ({formatCounts(view.counts)}). Your text is not shown.</span> : null,
    not_checked: <span className="muted">Not processed. Your text is not shown.</span>,
  }[view.state];
  return (
    <div className="bubble bubble--user" data-testid="user-bubble">
      {body}
    </div>
  );
}

function AssistantBubble({ turn }: { turn: Turn }) {
  const waiting = !turn.assistantText && !turn.error && !turn.done && !turn.interrupted;
  return (
    <div className="bubble bubble--agent" data-testid="assistant-bubble" aria-busy={waiting}>
      {turn.cacheHit && <span className="badge badge--cache">From cache</span>}
      {turn.done && sourceLabel(turn.done.source) && <span className="badge badge--source">{sourceLabel(turn.done.source)}</span>}
      {turn.assistantText && <p className="bubble__text">{turn.assistantText}</p>}
      {waiting && <span className="typing" aria-label="Agent is answering" />}
      {turn.error && <p className="bubble__error">{turn.error.message}</p>}
      {turn.interrupted && <p className="bubble__note">Answer interrupted: the connection dropped.</p>}
      {turn.done?.status === "needs_human" && <p className="bubble__note">Handed to a person for review.</p>}
    </div>
  );
}

const STATUS_TEXT: Record<SocketStatus, string> = {
  idle: "Pick a customer to start",
  connecting: "Connecting",
  open: "Connected",
  reconnecting: "Reconnecting",
  failed: "Disconnected",
  closed: "Session ended",
};

export function ChatPanel({ chat, status, statusMessage, customerId, onSend, onRestart }: Props) {
  const [draft, setDraft] = useState("");
  const canSend = status === "open" && !chat.busy && draft.trim().length > 0;

  const submit = (e?: FormEvent) => {
    e?.preventDefault();
    if (!canSend) return;
    onSend(draft.trim());
    setDraft("");
  };
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) submit(e);
  };

  return (
    <div className="chat">
      <p className={`conn conn--${status}`} role="status">
        <span className="conn__dot" aria-hidden="true" />
        {STATUS_TEXT[status]}
        {customerId && (
          <span className="conn__who">
            Chatting as <code>{customerId}</code>
          </span>
        )}
        {chat.notice && status !== "open" && <span className="conn__reason">{chat.notice.message}</span>}
      </p>
      {status === "failed" && (
        <div className="notice notice--error" role="alert">
          <p>{statusMessage ?? "The connection failed."}</p>
          <button type="button" className="btn btn--quiet" onClick={onRestart}>
            Start a new session
          </button>
        </div>
      )}
      <ol className="thread" aria-label="Conversation" aria-live="polite">
        {chat.turns.length === 0 && <li className="thread__empty">Ask about an order, a refund or the return policy.</li>}
        {chat.turns.map((turn) => (
          <li key={turn.id} className="thread__turn">
            <UserBubble view={turn.user} />
            <AssistantBubble turn={turn} />
          </li>
        ))}
        {chat.decisions.map((d) => (
          <li key={`decision-${d.refund_id}`} className="thread__turn">
            <p className={`decision decision--${d.status}`} data-testid="decision-notice" data-status={d.status}>
              {d.status === "approved"
                ? `Good news: a person approved the refund for order ${d.order_id}.`
                : `A person reviewed the refund for order ${d.order_id} and rejected it.`}
            </p>
          </li>
        ))}
      </ol>
      <form className="composer" onSubmit={submit}>
        <label htmlFor="chat-input" className="sr-only">
          Message
        </label>
        <textarea
          id="chat-input"
          rows={2}
          maxLength={MAX_CHARS}
          value={draft}
          placeholder="Write a message. Enter sends, Shift+Enter adds a line."
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKey}
        />
        <button type="submit" className="btn" disabled={!canSend}>
          Send
        </button>
      </form>
    </div>
  );
}
