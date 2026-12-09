import { useState, type FormEvent } from "react";
import type { SimulatedReply } from "../lib/api";

type Exchange = {
  id: number;
  status: "waiting" | "done" | "failed";
  reply?: string | null;
  eventId?: number;
  eventStatus?: string;
  error?: string;
};

type Props = {
  customerId: string;
  simulate: (customerId: string, text: string) => Promise<SimulatedReply>;
};

/**
 * SIMULATED WhatsApp: posts to the demo-only /simulate endpoint, which stores the message as a webhook event and runs
 * it through the same store-and-process path as a signed webhook. Nothing reaches WhatsApp. The server does not echo
 * the (unmasked) message, so the outgoing bubble shows a placeholder; the reply is the masked text the server stored.
 */
export function WhatsAppSimulator({ customerId, simulate }: Props) {
  const [draft, setDraft] = useState("");
  const [log, setLog] = useState<Exchange[]>([]);
  const busy = log.some((x) => x.status === "waiting");

  const update = (id: number, patch: Partial<Exchange>) => setLog((l) => l.map((x) => (x.id === id ? { ...x, ...patch } : x)));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const text = draft.trim();
    if (!text || busy) return;
    const id = log.length + 1;
    setLog((l) => [...l, { id, status: "waiting" }]);
    setDraft("");
    try {
      const res = await simulate(customerId, text);
      update(id, { status: "done", reply: res.reply, eventId: res.event_id, eventStatus: res.status });
    } catch (err) {
      update(id, { status: "failed", error: err instanceof Error ? err.message : "The simulator failed." });
    }
  };

  return (
    <section className="wa" aria-labelledby="wa-title">
      <header className="wa__head">
        <h2 id="wa-title">WhatsApp (simulated)</h2>
        <p>Messages go to the local webhook as customer {customerId}. Nothing is sent to WhatsApp; replies are stored, not delivered. The inspector shows the web chat only.</p>
      </header>
      <ol className="thread thread--wa" aria-label="Simulated WhatsApp conversation" tabIndex={0}>
        {log.length === 0 && <li className="empty">No simulated messages yet. Send one to see the reply the webhook stores.</li>}
        {log.map((x) => (
          <li key={x.id} className="thread__turn">
            <div className="bubble bubble--user">
              <span className="muted">Message sent to the webhook (your text is not echoed).</span>
            </div>
            {x.status === "waiting" && (
              <div className="bubble bubble--agent">
                <span className="typing" aria-hidden="true" />
                <span className="sr-only">Webhook is processing</span>
              </div>
            )}
            {x.status === "done" && (
              <div className="bubble bubble--agent">
                <p className="bubble__text">{x.reply ?? "No reply stored."}</p>
                <p className="bubble__meta">
                  Webhook event #{x.eventId}, status: {x.eventStatus}
                  {x.eventStatus === "failed" && " (the retry worker tries again later)"}
                </p>
              </div>
            )}
            {x.status === "failed" && (
              <div className="notice notice--error" role="alert">
                {x.error}
              </div>
            )}
          </li>
        ))}
      </ol>
      <form className="composer" onSubmit={submit}>
        <label htmlFor="wa-input" className="sr-only">
          WhatsApp message
        </label>
        <textarea id="wa-input" className="field" rows={2} maxLength={4000} value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Write a simulated WhatsApp message" />
        <button type="submit" className="btn" disabled={busy || !draft.trim()}>
          Send
        </button>
      </form>
    </section>
  );
}
