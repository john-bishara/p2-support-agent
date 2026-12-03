"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, type Approval, type AuditEvent, type Flow, type Message, type OutboxItem, type Role, type Session } from "@/lib/api";
import { countBy, intentLabel, money, roleLabel, statusLabel, statusTone } from "@/lib/labels";
import { ROI_DEFAULTS, formatEur, hoursSaved, monthlySaving, type RoiInputs } from "@/lib/roi";
import { Button, Pill, Section } from "./review/bits";
import { ApprovalRow, MessageDetail } from "./review/MessageDetail";

type Filter = "all" | "ready_to_approve" | "needs_human" | "escalated";

const FILTERS: { key: Filter; label: string }[] = [
  { key: "all", label: "All" },
  { key: "ready_to_approve", label: "Ready" },
  { key: "needs_human", label: "Needs a human" },
  { key: "escalated", label: "Escalated" },
];

const ROLES: Role[] = ["agent", "supervisor"];
const FLOWS: Flow[] = ["pipeline", "agent"];

const APPROVED_TEXT = "Approved. The request is in the outbox; no payment was made.";
const REJECTED_TEXT = "Request rejected.";

const EVENT_TEXT: Record<string, string> = {
  ingested: "Inbox loaded",
  approval_requested: "Request queued",
  approval_denied: "Approval refused (role too low)",
  approval_granted: "Approval granted",
  action_executed: "Request written to outbox",
  action_rejected: "Tool call rejected (no valid token)",
  approval_rejected: "Request rejected",
  draft_approved: "Reply approved",
  draft_rejected: "Reply rejected",
  draft_approval_denied: "Reply approval refused (role too low)",
};
// Run-level events (message_processed, kb_answer, whatsapp_*) are shown on the monitoring page, not here.

function describe(e: AuditEvent): string {
  const d = e.detail;
  const bits: string[] = [];
  if (d.approval_id !== undefined) bits.push(`request ${d.approval_id}`);
  if (d.message_id) bits.push(String(d.message_id));
  if (d.amount_eur) bits.push(money(String(d.amount_eur)));
  if (d.role) bits.push(`by ${d.role}`);
  if (d.required_role) bits.push(`needs ${d.required_role}`);
  return bits.join(", ");
}

function outboxLabel(o: OutboxItem): string {
  if (o.kind === "reply") return `Reply to ${String(o.message_id)}`;
  if (o.kind === "refund_request") return `Refund request ${money(String(o.amount_eur))}`;
  return "Return label request";
}

function errorText(err: unknown, role: Role): string {
  if (err instanceof ApiError && err.status === 403) {
    return `Your role (${roleLabel(role)}) cannot approve this. ${err.message}.`;
  }
  return err instanceof Error ? err.message : "Something went wrong.";
}

type BenchData = { messages: Message[]; approvals: Approval[]; outbox: OutboxItem[]; audit: AuditEvent[] };

async function loadBench(): Promise<BenchData> {
  const [m, a, o, e] = await Promise.all([api.messages(), api.approvals(), api.outbox(), api.audit()]);
  return { messages: m.messages, approvals: a.approvals, outbox: o.items, audit: e.events };
}

export default function ReviewBench() {
  const [mode, setMode] = useState<{ mode: string; label: string; demo_logins?: boolean } | null>(null);
  // Who is signed in comes from the API (signed session cookie), never from a switch in the page.
  const [session, setSession] = useState<Session | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const role: Role = session?.role ?? "agent";
  const readOnly = Boolean(session?.read_only); // public demo: look around, change nothing
  const [flow, setFlow] = useState<Flow>("pipeline");
  const [{ messages, approvals, outbox, audit }, setBench] = useState<BenchData>({
    messages: [], approvals: [], outbox: [], audit: [],
  });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [roi, setRoi] = useState<RoiInputs>(ROI_DEFAULTS);
  const detailRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let alive = true;
    Promise.all([api.mode(), api.me().catch(() => null)])
      .then(async ([md, me]) => {
        if (!alive) return;
        setMode(md);
        setSession(me);
        setAuthChecked(true);
        if (me) setBench(await loadBench());
      })
      .catch(() => alive && setMode({ mode: "unknown", label: "API unreachable" }));
    return () => {
      alive = false;
    };
  }, []);

  const run = useCallback(async <T,>(fn: () => Promise<T>, success: string | ((result: T) => string)) => {
    setBusy(true);
    setNotice(null);
    try {
      const result = await fn();
      setNotice({ tone: "ok", text: typeof success === "function" ? success(result) : success });
    } catch (err) {
      setNotice({ tone: "error", text: errorText(err, role) });
    } finally {
      await loadBench().then(setBench).catch(() => undefined);
      setBusy(false);
    }
  }, [role]);

  const signIn = async (user: Role, password: string) => {
    const s = await api.login(user, password);
    setSession(s);
    setBench(await loadBench());
  };
  const signOut = async () => {
    await api.logout().catch(() => undefined);
    setSession(null);
    setBench({ messages: [], approvals: [], outbox: [], audit: [] });
  };

  const approveRequest = (a: Approval) => run(() => api.approve(a.id), APPROVED_TEXT);
  const rejectRequest = (a: Approval) => run(() => api.reject(a.id), REJECTED_TEXT);

  const selected = messages.find((m) => m.id === selectedId) ?? null;
  const statusCounts = useMemo(() => countBy(messages, (m) => m.status), [messages]);
  const intentCounts = useMemo(() => countBy(messages, (m) => m.intent), [messages]);
  const visible = filter === "all" ? messages : messages.filter((m) => m.status === filter);
  const pending = approvals.filter((a) => a.status === "pending");

  const select = (id: string) => {
    setSelectedId(id);
    setNotice(null);
    // Bring the draft into view on phones, and on desktop whenever the page is scrolled past its top.
    requestAnimationFrame(() => {
      const el = detailRef.current;
      if (!el) return;
      const narrow = window.matchMedia("(max-width: 1023px)").matches;
      if (narrow || el.getBoundingClientRect().top < 0) el.scrollIntoView({ block: "start" });
    });
  };

  return (
    <div className="mx-auto max-w-[1440px] px-4 pb-16 sm:px-6">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line py-4">
        <div>
          <h1 className="text-2xl font-bold">Support review</h1>
          <p className="text-sm text-moss">Beispiel Outdoor GmbH — AI drafts, checked against order data, approved by people.</p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Link href="/monitoring" className="text-sm font-bold text-glacier underline underline-offset-2">Monitoring</Link>
          <span
            data-testid="mode-badge"
            className={`rounded-md border-2 px-2.5 py-1 text-sm font-bold ${mode?.mode === "live" ? "border-amber text-amber" : "border-glacier text-glacier"}`}
          >
            {mode?.label ?? "…"}
          </span>
          {session && !readOnly && (
            <span className="flex items-center gap-2 text-sm" data-testid="signed-in">
              Signed in as <strong>{roleLabel(session.role)}</strong>
              <button type="button" onClick={signOut} className="font-bold text-glacier underline underline-offset-2">Sign out</button>
            </span>
          )}
          {session && !readOnly && (<>
          <fieldset className="flex rounded-lg border border-line bg-panel p-0.5" data-testid="flow-toggle">
            <legend className="sr-only">Flow</legend>
            {FLOWS.map((f) => (
              <label key={f} className={`cursor-pointer rounded-md px-3 py-1.5 text-sm font-bold ${flow === f ? "bg-glacier text-white" : "text-moss"}`}
                title={f === "agent" ? "The model chooses the tools (max 4 calls)" : "Fixed tool calls (baseline)"}>
                <input type="radio" name="flow" value={f} checked={flow === f} onChange={() => setFlow(f)} className="sr-only" />
                {f === "agent" ? "Agent" : "Pipeline"}
              </label>
            ))}
          </fieldset>
          <Button disabled={busy} onClick={() => run(async () => { const r = await api.ingest(flow); return r.count; }, (count) => `Inbox loaded (${flow}): ${count} messages checked.`)}>
            Load inbox
          </Button>
          </>)}
        </div>
      </header>

      {readOnly && (
        <p role="status" data-testid="public-demo" className="mt-4 rounded-md bg-glacier-soft px-3 py-2 text-sm text-glacier">
          <strong>Read-only public demo.</strong> The 40 sample messages were checked with scripted demo drafts (some deliberately bad, to show the checks). You can open
          every draft and its evidence; approving, rejecting and loading are turned off here.
        </p>
      )}

      {authChecked && !session && <LoginPanel demo={Boolean(mode?.demo_logins)} onSignIn={signIn} />}

      {notice && (
        <p role={notice.tone === "error" ? "alert" : "status"}
          className={`fixed inset-x-4 bottom-4 z-20 rounded-lg border px-4 py-3 text-sm font-bold shadow-lg sm:left-auto sm:max-w-md ${notice.tone === "error" ? "border-alert/40 bg-alert-soft text-alert" : "border-spruce/30 bg-ok-soft text-spruce-dark"}`}>
          {notice.text}
        </p>
      )}

      {session && (
      <div className="mt-4 grid gap-4 lg:grid-cols-[minmax(260px,320px)_minmax(0,1fr)_minmax(280px,340px)]">
        <nav aria-label="Inbox" className="min-w-0">
          <Section title={`Inbox (${messages.length})`}>
            {messages.length === 0 ? (
              <p className="text-sm text-moss">No messages yet. Choose “Load inbox” to check the 40 sample messages.</p>
            ) : (
              <>
                <div className="mb-3 flex flex-wrap gap-1.5" role="group" aria-label="Filter by status">
                  {FILTERS.map((f) => (
                    <button key={f.key} type="button" aria-pressed={filter === f.key} onClick={() => setFilter(f.key)}
                      className={`rounded-full border px-2.5 py-1 text-[13px] font-bold ${filter === f.key ? "border-pine bg-pine text-white" : "border-line text-moss"}`}>
                      {f.label} {f.key === "all" ? messages.length : (statusCounts[f.key] ?? 0)}
                    </button>
                  ))}
                </div>
                <p className="mb-2 text-xs text-moss" aria-label="Messages per intent">
                  {Object.entries(intentCounts).sort((a, b) => b[1] - a[1]).map(([k, v]) => `${intentLabel(k)} ${v}`).join(", ")}
                </p>
                <ul className="-mx-2 max-h-[70vh] space-y-1 overflow-y-auto">
                  {visible.map((m) => (
                    <li key={m.id}>
                      <button type="button" onClick={() => select(m.id)} aria-current={m.id === selectedId}
                        className={`w-full rounded-lg px-2 py-2 text-left ${m.id === selectedId ? "bg-glacier-soft" : "hover:bg-paper"}`}>
                        <span className="block truncate text-sm font-bold">{m.subject}</span>
                        <span className="mt-1 flex flex-wrap items-center gap-1.5">
                          <Pill tone={statusTone(m.status)}>{statusLabel(m.status)}</Pill>
                          <span className="text-xs text-moss">{intentLabel(m.intent)}</span>
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </Section>
        </nav>

        <main ref={detailRef} className="min-w-0 scroll-mt-4">
          <MessageDetail
            message={selected}
            approvals={approvals}
            role={role}
            busy={busy || readOnly}
            onApproveDraft={(m) => run(() => api.approveDraft(m.draft!.id), "Reply saved to the outbox. Nothing was sent.")}
            onRejectDraft={(m) => run(() => api.rejectDraft(m.draft!.id), "Reply rejected.")}
            onApprove={approveRequest}
            onReject={rejectRequest}
            onRetryWriteback={(m) => run(() => api.retryWriteback(m.draft!.id), "Tried the Intercom note again.")}
          />
        </main>

        <aside className="min-w-0 space-y-4" aria-label="Approvals, outbox and audit log">
          <Section title={`Approval queue (${pending.length})`} aside={<span className="text-xs text-moss">No payment is made</span>}>
            {pending.length === 0 ? <p className="text-sm text-moss">Nothing is waiting for approval.</p> : (
              <ul className="max-h-[60vh] space-y-2 overflow-y-auto">
                {pending.map((a) => (
                  <ApprovalRow key={a.id} a={a} role={role} busy={busy || readOnly} compact
                    onApprove={approveRequest} onReject={rejectRequest} />
                ))}
              </ul>
            )}
          </Section>
          <Section title={`Outbox (${outbox.length})`} aside={<span className="text-xs text-moss">Nothing is sent</span>}>
            {outbox.length === 0 ? <p className="text-sm text-moss">Approved replies and requests appear here.</p> : (
              <ul className="space-y-1.5 text-sm">
                {outbox.map((o) => (
                  <li key={o.file} className="flex justify-between gap-2 border-b border-line pb-1.5 last:border-0">
                    <span>{outboxLabel(o)}</span>
                    <span className="shrink-0 text-moss">by {String(o.approved_by_role)}</span>
                  </li>
                ))}
              </ul>
            )}
          </Section>
          <Section title="Audit log">
            {audit.length === 0 ? <p className="text-sm text-moss">Every approval step is recorded here.</p> : (
              <ol className="max-h-72 space-y-1.5 overflow-y-auto text-sm" reversed>
                {[...audit].reverse().filter((e) => e.event in EVENT_TEXT && e.event !== "approval_requested").slice(0, 40).map((e) => (
                  <li key={e.id} className={e.event.includes("denied") || e.event.includes("rejected") ? "text-alert" : ""}>
                    <span className="font-bold">{EVENT_TEXT[e.event] ?? e.event}</span>
                    <span className="text-moss"> {describe(e)}</span>
                  </li>
                ))}
              </ol>
            )}
          </Section>
        </aside>
      </div>
      )}

      <section aria-labelledby="roi-title" className="mt-8 rounded-xl border border-line bg-panel p-4 sm:p-6">
        <div className="flex flex-wrap items-baseline justify-between gap-4">
          <h2 id="roi-title" className="text-lg font-bold">What this could save per month</h2>
          <p className="text-3xl font-bold text-spruce-dark" data-testid="roi-saving" aria-live="polite">
            {formatEur(monthlySaving(roi))}
          </p>
        </div>
        <p className="mt-1 max-w-[75ch] text-sm text-moss">
          Tickets × routine share × minutes saved ÷ 60 × hourly cost = {hoursSaved(roi)} hours a month. The first three values are
          estimates, so change them to your own numbers. Avoided wrong-refund costs are not counted.
        </p>
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {([
            ["ticketsPerMonth", "Tickets per month", "estimate", 1, 0],
            ["routineShare", "Routine share (0–1)", "estimate", 0.05, 0],
            ["minutesSavedPerTicket", "Minutes saved per ticket", "estimate", 0.5, 0],
            ["loadedHourlyCost", "Hourly cost (EUR)", "Destatis 2025", 1, 0],
          ] as const).map(([key, label, source, step, min]) => (
            <label key={key} className="block text-sm">
              <span className="font-bold">{label}</span>
              <span className="ml-1 text-xs text-moss">({source})</span>
              <input
                type="number" inputMode="decimal" step={step} min={min}
                value={roi[key]}
                onChange={(e) => setRoi({ ...roi, [key]: Number(e.target.value) })}
                className="mt-1 block w-full rounded-lg border border-line bg-white px-3 py-2 text-base"
              />
            </label>
          ))}
        </div>
      </section>
    </div>
  );
}

// Sign-in form. Passwords go only to the API (/api/auth/login), which sets an HttpOnly session cookie.
function LoginPanel({ demo, onSignIn }: { demo: boolean; onSignIn: (user: Role, password: string) => Promise<void> }) {
  const [user, setUser] = useState<Role>("agent");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSignIn(user, password);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="mx-auto mt-10 max-w-sm space-y-3 rounded-xl border border-line bg-panel p-6" aria-labelledby="login-title">
      <h2 id="login-title" className="text-lg font-bold">Sign in to review</h2>
      <label className="block text-sm">
        <span className="font-bold">User</span>
        <select value={user} onChange={(e) => setUser(e.target.value as Role)} className="mt-1 block w-full rounded-lg border border-line bg-white px-3 py-2">
          {ROLES.map((r) => <option key={r} value={r}>{roleLabel(r)}</option>)}
        </select>
      </label>
      <label className="block text-sm">
        <span className="font-bold">Password</span>
        <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)}
          className="mt-1 block w-full rounded-lg border border-line bg-white px-3 py-2" required />
      </label>
      {error && <p role="alert" className="rounded-md bg-alert-soft px-3 py-2 text-sm font-bold text-alert">{error}</p>}
      <button type="submit" disabled={busy || !password}
        className="rounded-lg bg-pine px-4 py-2 text-sm font-bold text-white disabled:opacity-50">Sign in</button>
      {demo && (
        <p className="text-xs text-moss">Local demo: agent / <code>agent-demo</code>, supervisor / <code>supervisor-demo</code>.</p>
      )}
    </form>
  );
}
