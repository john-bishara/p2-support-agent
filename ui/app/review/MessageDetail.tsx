"use client";

import type { Approval, Message, Role } from "@/lib/api";
import { intentLabel, money, roleLabel, statusLabel, statusTone } from "@/lib/labels";
import { AiLabel, Button, Pill } from "./bits";

const TOOL_NAME: Record<string, string> = {
  get_order: "order data",
  get_tracking: "tracking data",
  get_product: "product data",
  search_policy: "policy documents",
};

function Ledger({ message }: { message: Message }) {
  const facts = message.draft?.grounding.facts ?? [];
  if (facts.length === 0) {
    return <p className="text-sm text-moss">This draft states no amounts, dates, order numbers or tracking IDs.</p>;
  }
  return (
    <table className="w-full border-collapse text-sm">
      <caption className="sr-only">Every fact in the draft and where it was found</caption>
      <thead>
        <tr className="text-left text-moss">
          <th scope="col" className="py-1 pr-3 font-normal">Fact in the draft</th>
          <th scope="col" className="py-1 pr-3 font-normal">Kind</th>
          <th scope="col" className="py-1 font-normal">Found in</th>
        </tr>
      </thead>
      <tbody>
        {facts.map((f) => (
          <tr key={`${f.kind}-${f.value}`} className="border-t border-line">
            <td className={`py-1.5 pr-3 font-bold ${f.grounded ? "" : "text-alert line-through decoration-2"}`}>{f.value}</td>
            <td className="py-1.5 pr-3 text-moss">{f.kind}</td>
            <td className="py-1.5">
              {f.grounded ? (
                <span className="text-spruce-dark">✓ {TOOL_NAME[f.source ?? ""] ?? f.source}</span>
              ) : (
                <span className="font-bold text-alert">✗ not in order data</span>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function MessageDetail({
  message, approvals, role, busy, onApproveDraft, onRejectDraft, onApprove, onReject, onRetryWriteback,
}: {
  message: Message | null;
  approvals: Approval[];
  role: Role;
  busy: boolean;
  onApproveDraft: (m: Message) => void;
  onRejectDraft: (m: Message) => void;
  onApprove: (a: Approval) => void;
  onReject: (a: Approval) => void;
  onRetryWriteback?: (m: Message) => void;
}) {
  if (!message) {
    return (
      <div className="grid min-h-64 place-items-center rounded-xl border border-dashed border-line p-8 text-center text-moss">
        <p>Pick a message on the left to review its draft.</p>
      </div>
    );
  }
  const d = message.draft;
  const mine = approvals.filter((a) => a.message_id === message.id);
  const blocked = message.status === "needs_human" && message.reasons.length > 0;

  return (
    <article className="space-y-4" aria-labelledby="msg-subject">
      <div className="rounded-xl border border-line bg-panel p-4">
        <div className="flex flex-wrap items-center gap-2">
          <Pill tone={statusTone(message.status)}>{statusLabel(message.status)}</Pill>
          <Pill tone="muted">{intentLabel(message.intent)}</Pill>
          <span className="text-sm text-moss">{message.language === "de" ? "Deutsch" : "English"}</span>
        </div>
        <h2 id="msg-subject" className="mt-2 text-xl font-bold">{message.subject}</h2>
        <p className="text-sm text-moss">
          From {message.from_name}
          {message.channel === "whatsapp" ? " via WhatsApp" : <> &lt;{message.from_email}&gt;</>}
          {message.channel_meta && !message.channel_meta.sender_verified && " (number not linked to a customer)"}
        </p>
        <p className="mt-3 max-w-[70ch] whitespace-pre-line text-[15px]">{message.body}</p>
      </div>

      {message.kb && (
        <div className="rounded-xl border border-line bg-panel p-4">
          <h3 className="text-base font-bold">Knowledge base</h3>
          {message.kb.status === "answered" ? (
            <>
              <p className="mt-1 max-w-[70ch] text-[15px]">{message.kb.answer}</p>
              <ul className="mt-2 space-y-1" aria-label="Sources">
                {message.kb.citations.map((c) => (
                  <li key={c.passage_id} className="text-sm text-moss">
                    Source: {c.doc}, section &quot;{c.section}&quot; — <q>{c.quote}</q>
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <>
              <p className="mt-1 text-sm">No supported answer in the knowledge base: a person answers this.</p>
              <p className="mt-0.5 text-xs text-moss">Why: {message.kb.reasons.join("; ")}</p>
            </>
          )}
        </div>
      )}

      {message.status === "needs_human" && !d && (
        <div role="status" className="rounded-xl border-2 border-amber bg-amber-soft p-4">
          <p className="font-bold text-[#6b4500]">Needs a human — no draft was written.</p>
          <ul className="mt-1 list-disc pl-5 text-sm">
            {message.reasons.map((r) => <li key={r}>{r}</li>)}
          </ul>
        </div>
      )}

      <FlowNote message={message} />

      {message.status === "escalated" && (
        <div role="status" className="rounded-xl border-2 border-alert bg-alert-soft p-4">
          <p className="font-bold text-alert">Escalated to a human — no draft was written.</p>
          <p className="mt-1 text-sm">{message.reasons[0]}</p>
        </div>
      )}

      {d && (
        <div className={`rounded-xl border-2 bg-panel p-4 ${blocked ? "border-alert" : "border-spruce/40"}`}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-base font-bold">Draft reply</h3>
            <AiLabel />
          </div>
          {message.ai_source?.draft && (
            <p className="mt-1 text-xs text-moss">AI source: {message.ai_source.draft}</p>
          )}

          {blocked && (
            <ul className="mt-3 space-y-1" aria-label="Why this draft is blocked">
              {message.reasons.map((r) => (
                <li key={r} className="rounded-md bg-alert-soft px-3 py-1.5 text-sm font-bold text-alert">{r}</li>
              ))}
            </ul>
          )}
          {!blocked && d.grounding.ok && (
            <p className="mt-3 text-sm font-bold text-spruce-dark">✓ Every fact was found in the order data and the draft follows the shop policy.</p>
          )}

          {d.reply ? (
            <blockquote className="mt-3 max-w-[70ch] whitespace-pre-line border-l-4 border-glacier/50 pl-4 text-[15px]">{d.reply}</blockquote>
          ) : (
            <p className="mt-3 text-sm text-moss">The model returned unusable output, so nothing is shown. A person writes this reply.</p>
          )}

          <div className="mt-4">
            <h4 className="mb-1 text-sm font-bold">Evidence check</h4>
            <Ledger message={message} />
          </div>

          {message.status === "ready_to_approve" && (
            <div className="mt-4 flex flex-wrap gap-2">
              <Button disabled={busy} onClick={() => onApproveDraft(message)}>Approve reply</Button>
              <Button kind="secondary" disabled={busy} onClick={() => onRejectDraft(message)}>Reject reply</Button>
            </div>
          )}
          {message.status === "approved" && (
            <p role="status" className="mt-4 rounded-md bg-glacier-soft px-3 py-2 text-sm font-bold text-glacier">
              Reply saved to the outbox. Nothing was sent.
            </p>
          )}
          {message.writeback?.status === "written" && (
            <p role="status" className="mt-2 text-sm text-moss">Written to the Intercom conversation as an internal note.</p>
          )}
          {message.writeback?.status === "failed" && (
            <div role="alert" className="mt-2 space-y-2 rounded-md bg-alert-soft px-3 py-2 text-sm text-alert">
              <p className="font-bold">Intercom note not written: {message.writeback.detail}</p>
              {onRetryWriteback && (
                <Button kind="secondary" disabled={busy} onClick={() => onRetryWriteback(message)}>Try again</Button>
              )}
            </div>
          )}
        </div>
      )}

      {mine.length > 0 && (
        <div className="rounded-xl border border-line bg-panel p-4">
          <h3 className="text-base font-bold">Approval requests for this message</h3>
          <p className="mt-0.5 text-xs text-moss">Each request is decided separately from the reply.</p>
          <ul className="mt-2 space-y-2">
            {mine.map((a) => (
              <ApprovalRow key={a.id} a={a} role={role} busy={busy} onApprove={onApprove} onReject={onReject} />
            ))}
          </ul>
        </div>
      )}
    </article>
  );
}

export function ApprovalRow({
  a, role, busy, onApprove, onReject, compact = false,
}: {
  a: Approval; role: Role; busy: boolean; onApprove: (a: Approval) => void; onReject: (a: Approval) => void;
  compact?: boolean;
}) {
  const what = a.kind === "refund_request" ? `Refund request ${money(a.payload.amount_eur ?? 0)}` : "Return label request";
  const needsSupervisor = a.required_role === "supervisor";
  return (
    <li className="rounded-lg border border-line p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-bold">{what}</span>
        <span className="text-sm text-moss">order #{a.payload.order_id}{compact ? `, ${a.message_id}` : ""}</span>
        {needsSupervisor && (
          <Pill tone="warn">
            {Number(a.payload.amount_eur ?? 0) > 50
              ? "Above €50 cap — supervisor approval"
              : "Refunds for this order exceed €50 — supervisor approval"}
          </Pill>
        )}
        {a.status !== "pending" && <Pill tone={a.status === "approved" ? "done" : "muted"}>{a.status}</Pill>}
      </div>
      {a.status === "pending" && (
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <Button disabled={busy} onClick={() => onApprove(a)}>{compact ? "Approve" : `Approve as ${roleLabel(role)}`}</Button>
          <Button kind="secondary" disabled={busy} onClick={() => onReject(a)}>Reject</Button>
          {!compact && <span className="text-xs text-moss">No payment is made. Approval writes a request to the outbox.</span>}
        </div>
      )}
    </li>
  );
}

// Which flow produced this record, and (agent flow) which tools the model chose.
function FlowNote({ message }: { message: Message }) {
  if (message.flow !== "agent") {
    return <p className="text-xs text-moss">Flow: pipeline (tools chosen by fixed rules)</p>;
  }
  const calls = message.agent?.tool_calls ?? [];
  return (
    <p className="text-xs text-moss" data-testid="agent-tools">
      Flow: agent. Tools the model chose ({calls.length} of max {message.agent?.max_tool_calls ?? 4}):{" "}
      {calls.length ? calls.map((c) => `${c.tool}(${Object.values(c.args).map(String).join(", ")})`).join(" → ") : "none"}
    </p>
  );
}
