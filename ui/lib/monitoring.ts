// Monitoring summary over the PII-free run events the API returns (one per processed message).
// Pure functions, unit-tested with node --test.

export type Run = {
  ts: string;
  message_id: string;
  channel: string | null;
  status: string;
  intent: string | null;
  escalation_reason: string | null;
  first_reason: string | null;
  mode: string;
  ai_output: boolean;
  processing_ms: number | null;
  model_calls: number | null;
  // Measured from the token usage the model call reported; null when the answer has no usage (older recordings).
  input_tokens: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
};

export type Summary = {
  runs: number;
  ready: number;
  needsHuman: number;
  escalated: number;
  escalationRate: number;
  handOffRate: number;
  noAiOutput: number;
  p50Ms: number;
  p95Ms: number;
  measuredRuns: number; // runs whose cost was measured (cost_usd not null)
  costPerTicketUsd: number | null; // mean over measured runs; null when none was measured
  totalCostUsd: number;
  byChannel: Record<string, number>;
  topReasons: { reason: string; count: number }[];
};

// Nearest-rank percentile; 0 for an empty list.
export function percentile(values: number[], p: number): number {
  const v = values.filter((x) => Number.isFinite(x)).sort((a, b) => a - b);
  if (v.length === 0) return 0;
  const rank = Math.min(v.length, Math.max(1, Math.ceil((p / 100) * v.length)));
  return v[rank - 1];
}

// Group reasons by their kind: drop the customer-specific tail ("(matched: …)", amounts) so they can be counted.
export function reasonKey(reason: string): string {
  return reason.replace(/\s*\(matched:.*\)$/, "").replace(/\s*\(.*\)$/, "").trim();
}

export function summarize(runs: Run[]): Summary {
  const n = runs.length;
  const count = (s: string) => runs.filter((r) => r.status === s).length;
  const escalated = count("escalated");
  const needsHuman = count("needs_human");
  const byChannel: Record<string, number> = {};
  const reasons = new Map<string, number>();
  let cost = 0;
  let measured = 0;
  for (const r of runs) {
    const ch = r.channel ?? "unknown";
    byChannel[ch] = (byChannel[ch] ?? 0) + 1;
    if (r.cost_usd !== null && r.cost_usd !== undefined) {
      cost += r.cost_usd;
      measured += 1;
    }
    if (r.status !== "ready_to_approve" && r.first_reason) {
      const k = reasonKey(r.first_reason);
      reasons.set(k, (reasons.get(k) ?? 0) + 1);
    }
  }
  const ms = runs.map((r) => r.processing_ms ?? NaN);
  return {
    runs: n,
    ready: count("ready_to_approve"),
    needsHuman,
    escalated,
    escalationRate: n ? escalated / n : 0,
    handOffRate: n ? (needsHuman + escalated) / n : 0,
    noAiOutput: runs.filter((r) => !r.ai_output && r.status !== "escalated").length,
    p50Ms: percentile(ms, 50),
    p95Ms: percentile(ms, 95),
    measuredRuns: measured,
    costPerTicketUsd: measured ? cost / measured : null,
    totalCostUsd: cost,
    byChannel,
    topReasons: [...reasons.entries()]
      .map(([reason, c]) => ({ reason, count: c }))
      .sort((a, b) => b.count - a.count || a.reason.localeCompare(b.reason))
      .slice(0, 6),
  };
}

export function formatUsd(v: number | null): string {
  if (v === null) return "not measured";
  if (v === 0) return "$0";
  return v < 0.01 ? `$${v.toFixed(6)}` : `$${v.toFixed(2)}`;
}
