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

type CardProps = {
  pending: Pending;
  code: string;
  onCode: (code: string) => void;
  onApprove: () => void;
  onReject: () => void;
};

function PendingCard({ pending: p, code, onCode, onApprove, onReject }: CardProps) {
  return (
    <li className="refund" data-testid={`pending-${p.id}`}>
      <div className="refund__head">
        <h3>Refund #{p.id}</h3>
        <span>
          for order <code>{p.order_id}</code>
        </span>
        <span className="refund__amount">{eur(p.amount_cents)}</span>
      </div>
      <dl className="refund__facts">
        <dt>Asked</dt>
        <dd>{time(p.created_at)}</dd>
        <dt>Code valid until</dt>
        <dd>{time(p.expires_at)}</dd>
      </dl>
      {p.prior_rejected_refund_ids.length > 0 && (
        <p className="refund__warn">
          <strong>Rejected before:</strong> {p.prior_rejected_refund_ids.map((id) => `#${id}`).join(", ")}.
        </p>
      )}
      <div className="refund__actions">
        <div className="refund__code">
          <label htmlFor={`code-${p.id}`} className="label">
            Approval code for refund {p.id}
          </label>
          <input id={`code-${p.id}`} className="field" type="password" autoComplete="off" value={code} onChange={(e) => onCode(e.target.value)} />
        </div>
        <button type="button" className="btn" disabled={!code} onClick={onApprove}>
          Approve
        </button>
        <button type="button" className="btn btn--quiet" onClick={onReject}>
          Reject
        </button>
      </div>
    </li>
  );
}

function ReviewCard({ item: r, onReviewed }: { item: ToReview; onReviewed: () => void }) {
  return (
    <li className="refund refund--review" data-testid={`review-${r.id}`}>
      <div className="refund__head">
        <h3>Refund #{r.id}</h3>
        <span>
          for order <code>{r.order_id}</code>
        </span>
        <span className="refund__amount">{eur(r.amount_cents)}</span>
      </div>
      <dl className="refund__facts">
        <dt>Approved by the rules</dt>
        <dd>{time(r.created_at)}.</dd>
      </dl>
      <div className="refund__actions">
        <button type="button" className="btn btn--quiet" onClick={onReviewed}>
          Mark reviewed
        </button>
      </div>
    </li>
  );
}

export function ApproverApp({ api }: Props) {
  const [token, setToken] = useState("");
  const [pending, setPending] = useState<Pending[] | null>(null);
  const [review, setReview] = useState<ToReview[]>([]);
  const [codes, setCodes] = useState<Record<number, string>>({});
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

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
      setLoading(true);
      try {
        const [p, r] = await Promise.all([api.listPending(token), api.listReview(token)]);
        setPending(p);
        setReview(r);
      } finally {
        setLoading(false);
      }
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
    <>
      <header className="band">
        <h1>Refund approvals (approver only)</h1>
        <p className="band__note">Local demo. Orders and customers are synthetic.</p>
      </header>
      <main className="approver" aria-busy={loading}>
        <form className="approver__login" onSubmit={submit} aria-label="Approver sign-in">
          <label htmlFor="approver-token" className="label">
            Approver token
          </label>
          <input
            id="approver-token"
            className="field"
            type="password"
            autoComplete="off"
            aria-describedby="approver-token-hint"
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
          <button type="submit" className="btn" disabled={!token}>
            Load
          </button>
          <p id="approver-token-hint" className="hint">
            Your own approver token. It stays in this tab's memory and is never stored.
          </p>
        </form>
        {message && (
          <p className="notice notice--ok" role="status">
            {message}
          </p>
        )}
        {error && (
          <p className="notice notice--error" role="alert">
            {error}
          </p>
        )}

        {loading && <p className="empty empty--loading">Loading the refunds…</p>}
        {!pending && !loading && !error && <p className="empty">Paste your approver token and choose Load to see the refunds waiting for you.</p>}

        {pending && (
          <section aria-label="Pending refunds">
            <h2>Waiting for a decision</h2>
            {pending.length === 0 ? (
              <p className="empty">Nothing is waiting. Refunds over the cap appear here when a customer asks for one.</p>
            ) : (
              <ul className="approver__list">
                {pending.map((p) => (
                  <PendingCard
                    key={p.id}
                    pending={p}
                    code={codes[p.id] ?? ""}
                    onCode={(code) => setCodes({ ...codes, [p.id]: code })}
                    onApprove={() => void decide("approved", () => api.redeem(token, codes[p.id] ?? ""))}
                    onReject={() => void decide("rejected", () => api.reject(token, p.id))}
                  />
                ))}
              </ul>
            )}
          </section>
        )}

        {pending && (
          <section aria-label="Auto-approved refunds to review">
            <h2>Approved by the rules, waiting for a review</h2>
            {review.length === 0 ? (
              <p className="empty">Nothing to review.</p>
            ) : (
              <ul className="approver__list">
                {review.map((r) => (
                  <ReviewCard key={r.id} item={r} onReviewed={() => void decide("reviewed", () => api.markReviewed(token, r.id))} />
                ))}
              </ul>
            )}
          </section>
        )}
      </main>
    </>
  );
}
