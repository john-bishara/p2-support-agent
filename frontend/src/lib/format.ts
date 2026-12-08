export const formatUsd = (usd: number): string => `$${usd.toFixed(6)}`;

export const formatEur = (eur: number): string => `€${eur.toFixed(2)}`;

/** {EMAIL: 1, phone: 2} -> "1 email, 2 phone" (kinds and counts only; the server never sends values). */
export const formatCounts = (counts: Record<string, number>): string =>
  Object.entries(counts)
    .map(([kind, n]) => `${n} ${kind.toLowerCase()}`)
    .join(", ") || "none";

/** `done.source` of a live model turn is "anthropic <model id>" (backend agent/llm.py AnthropicChatModel.source). */
const MODEL_PREFIX = "anthropic ";

export const isModelSource = (source: string): boolean => source.startsWith(MODEL_PREFIX);

const SOURCE_LABELS = new Map([
  ["offline template (no model)", "Offline template, no model"],
  ["knowledge base (verified quote)", "Knowledge base quote"],
]);

/** A short label for where an answer came from; null when another badge already says it (cache) or there is none. */
export function sourceLabel(source: string): string | null {
  if (isModelSource(source)) return `Answered by Claude (${source.slice(MODEL_PREFIX.length)})`;
  return SOURCE_LABELS.get(source) ?? null;
}

/** The running cost's caption: real spend is called real, never "synthetic". */
export function costNote(sources: string[]): string {
  if (sources.length === 0) return "USD, no turns yet";
  return sources.some(isModelSource) ? "USD, real Claude API spend" : "USD, no model calls so far";
}
