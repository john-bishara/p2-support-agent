"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { api, ApiError, type MonitoringData } from "@/lib/api";
import { statusLabel, statusTone } from "@/lib/labels";
import { formatUsd, summarize } from "@/lib/monitoring";
import { Pill, Section } from "../review/bits";

function Tile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="rounded-xl border border-line bg-panel px-4 py-3">
      <p className="text-xs font-bold uppercase tracking-wide text-moss">{label}</p>
      <p className="mt-1 text-2xl font-bold tabular-nums">{value}</p>
      {note && <p className="mt-0.5 text-xs text-moss">{note}</p>}
    </div>
  );
}

const pct = (v: number) => `${Math.round(v * 100)}%`;

export default function Monitoring() {
  const [data, setData] = useState<MonitoringData | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    api.monitoring().then((d) => alive && setData(d)).catch((e: unknown) => alive && setError(
      e instanceof ApiError && e.status === 401 ? "Sign in on the review page first." : e instanceof Error ? e.message : "API unreachable"));
    return () => { alive = false; };
  }, []);

  const s = useMemo(() => summarize(data?.runs ?? []), [data]);
  const recent = useMemo(() => [...(data?.runs ?? [])].reverse().slice(0, 25), [data]);

  return (
    <div className="mx-auto max-w-[1200px] space-y-4 px-4 pb-16 sm:px-6">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line py-4">
        <div>
          <h1 className="text-2xl font-bold">Monitoring</h1>
          <p className="text-sm text-moss">Recent runs from the audit log: outcomes, hand-offs, processing time and model cost measured from the API&apos;s token usage.</p>
        </div>
        <Link href="/" className="text-sm font-bold text-glacier underline underline-offset-2">Back to review</Link>
      </header>

      {error && <p role="alert" className="rounded-md bg-alert-soft px-3 py-2 text-sm font-bold text-alert">{error}</p>}
      {data && s.runs === 0 && <p className="text-moss">No runs yet. Load the inbox on the review page first.</p>}

      {data && s.runs > 0 && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Tile label="Runs" value={String(s.runs)} note={Object.entries(s.byChannel).map(([c, n]) => `${c} ${n}`).join(" · ")} />
            <Tile label="Ready to approve" value={pct(s.runs ? s.ready / s.runs : 0)} note={`${s.ready} drafts`} />
            <Tile label="Escalated" value={pct(s.escalationRate)} note={`${s.escalated} to a human, no draft`} />
            <Tile label="Needs a human" value={String(s.needsHuman)} note={`${s.noAiOutput} without AI output`} />
            <Tile label="Processing p50" value={`${s.p50Ms.toFixed(0)} ms`} note={data.latency_note} />
            <Tile label="Processing p95" value={`${s.p95Ms.toFixed(0)} ms`} />
            <Tile label="Model cost / ticket" value={formatUsd(s.costPerTicketUsd)} note={`${s.measuredRuns} of ${s.runs} runs measured. ${data.cost_note}`} />
            <Tile label="Model cost, measured runs" value={s.measuredRuns ? formatUsd(s.totalCostUsd) : "not measured"} />
          </div>

          <Section title="Why messages went to a person">
            {s.topReasons.length === 0 ? <p className="text-sm text-moss">None.</p> : (
              <ul className="space-y-1 text-sm">
                {s.topReasons.map((r) => (
                  <li key={r.reason} className="flex justify-between gap-4"><span>{r.reason}</span><span className="font-bold tabular-nums">{r.count}</span></li>
                ))}
              </ul>
            )}
          </Section>

          {Object.keys(data.channel_events).length > 0 && (
            <Section title="Channel events">
              <ul className="space-y-1 text-sm">
                {Object.entries(data.channel_events).map(([k, v]) => (
                  <li key={k} className="flex justify-between gap-4"><span>{k}</span><span className="font-bold tabular-nums">{v}</span></li>
                ))}
              </ul>
            </Section>
          )}

          <Section title="Recent runs" aside={<span className="text-xs text-moss">latest 25</span>}>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[640px] text-left text-sm">
                <thead className="text-xs uppercase text-moss">
                  <tr><th className="py-1 pr-3">Message</th><th className="pr-3">Channel</th><th className="pr-3">Outcome</th><th className="pr-3">Reason</th><th className="pr-3 text-right">ms</th><th className="text-right">Cost</th></tr>
                </thead>
                <tbody>
                  {recent.map((r, i) => (
                    <tr key={`${r.message_id}-${i}`} className="border-t border-line align-top">
                      <td className="py-1.5 pr-3 font-mono text-xs">{r.message_id}</td>
                      <td className="pr-3">{r.channel ?? "-"}</td>
                      <td className="pr-3"><Pill tone={statusTone(r.status)}>{statusLabel(r.status)}</Pill></td>
                      <td className="pr-3 text-moss">{r.first_reason ?? ""}</td>
                      <td className="pr-3 text-right tabular-nums">{r.processing_ms?.toFixed(0) ?? "-"}</td>
                      <td className="text-right tabular-nums">{formatUsd(r.cost_usd ?? null)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Section>
        </>
      )}
    </div>
  );
}
