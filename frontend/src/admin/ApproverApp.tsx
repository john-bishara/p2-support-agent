import { useState, type FormEvent } from "react";
import type { ApproverApi, Pending, ToReview } from "./approverApi";

/**
 * The approver's page (admin side only: served by `npm run admin` on 127.0.0.1:5183, never by the public nginx).
 * The approver pastes their own token (kept in memory only, never stored), sees the pending refunds with their
 * context, and approves one with the single-use code from their mailbox, or rejects it. Refunds the rules approved
 * on their own wait in the review list (SA-19). The api records the approver on every decision.
 */

const eur = (cents: number) => `EUR ${Math.floor(cents / 100)}.${String(cents % 100).padStart(2, "0")}`;
const time = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : "unknown");

type Props = { api: ApproverApi };

export function ApproverApp({ api }: Props) {
  const [token, setToken] = useState("");
  const [pending, setPending] = useState<Pending[] | null>(null);
  const [review, setReview] = useState<ToReview[]>([]);
  const [codes, setCodes] = useState<Record<number, string>>({});
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async (action: () => Promise<string | null>) => {
    setError(null);
    try {
      const done = await action();
      if (done) setMessage(done);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The request failed.");
    }
  };
  const load = () =>
    run(async () => {
      const [p, r] = await Promise.all([api.listPending(token), api.listReview(token)]);
      setPending(p);
      setReview(r);
      return null;
    });
  const decide = (verb: string, call: () => Promise<{ refund_id: number }>) =>
    run(async () => {
      const result = await call();
      await load();
      return `Refund #${result.refund_id} ${verb}.`;
    });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void load();
  };

  return (
    <main className="approver">
      <h1>Refund approvals (approver only)</h1>
      <form className="approver__login" onSubmit={submit}>
        <label htmlFor="approver-token">Approver token</label>
        <input id="approver-token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} />
        <button type="submit" className="btn" disabled={!token}>
          Load
        </button>
      </form>
      {message && <p role="status">{message}</p>}
      {error && <p role="alert">{error}</p>}

      {pending && (
        <section aria-label="Pending refunds">
          <h2>Waiting for a decision</h2>
          {pending.length === 0 ? (
            <p className="muted">Nothing is waiting.</p>
          ) : (
            <ul className="approver__list">
              {pending.map((p) => (
                <li key={p.id} data-testid={`pending-${p.id}`}>
                  <strong>Refund #{p.id}</strong> for order <code>{p.order_id}</code>: {eur(p.amount_cents)}, asked {time(p.created_at)},
                  code valid until {time(p.expires_at)}.
                  {p.prior_rejected_refund_ids.length > 0 && (
                    <span className="approver__warn"> Rejected before: {p.prior_rejected_refund_ids.map((id) => `#${id}`).join(", ")}.</span>
                  )}
                  <label htmlFor={`code-${p.id}`}>Approval code for refund {p.id}</label>
                  <input
                    id={`code-${p.id}`}
                    type="password"
                    autoComplete="off"
                    value={codes[p.id] ?? ""}
                    onChange={(e) => setCodes({ ...codes, [p.id]: e.target.value })}
                  />
                  <button type="button" className="btn" disabled={!codes[p.id]} onClick={() => void decide("approved", () => api.redeem(token, codes[p.id] ?? ""))}>
                    Approve
                  </button>
                  <button type="button" className="btn btn--quiet" onClick={() => void decide("rejected", () => api.reject(token, p.id))}>
                    Reject
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {pending && (
        <section aria-label="Auto-approved refunds to review">
          <h2>Approved by the rules, waiting for a review</h2>
          {review.length === 0 ? (
            <p className="muted">Nothing to review.</p>
          ) : (
            <ul className="approver__list">
              {review.map((r) => (
                <li key={r.id} data-testid={`review-${r.id}`}>
                  <strong>Refund #{r.id}</strong> for order <code>{r.order_id}</code>: {eur(r.amount_cents)}, {time(r.created_at)}.
                  <button type="button" className="btn btn--quiet" onClick={() => void decide("reviewed", () => api.markReviewed(token, r.id))}>
                    Mark reviewed
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </main>
  );
}
