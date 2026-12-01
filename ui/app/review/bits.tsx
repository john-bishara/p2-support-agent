import type { ReactNode } from "react";
import { AI_LABEL, type Tone } from "@/lib/labels";

const TONE: Record<Tone, string> = {
  ok: "bg-ok-soft text-spruce-dark border-spruce/30",
  warn: "bg-amber-soft text-[#6b4500] border-amber/40",
  stop: "bg-alert-soft text-alert border-alert/40",
  done: "bg-glacier-soft text-glacier border-glacier/30",
  muted: "bg-panel text-moss border-line",
};

const BUTTON_KIND = {
  primary: "bg-spruce text-white hover:bg-spruce-dark border-spruce",
  secondary: "bg-panel text-pine hover:bg-paper border-line",
};

export function Pill({ tone, children }: { tone: Tone; children: ReactNode }) {
  return (
    <span className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[12.5px] font-bold ${TONE[tone]}`}>
      {children}
    </span>
  );
}

export function AiLabel() {
  return (
    <span className="inline-flex items-center gap-1.5 rounded-md bg-glacier px-2 py-0.5 text-[12.5px] font-bold text-white">
      <svg aria-hidden width="12" height="12" viewBox="0 0 12 12"><path d="M6 0l1.6 4.4L12 6l-4.4 1.6L6 12 4.4 7.6 0 6l4.4-1.6z" fill="currentColor" /></svg>
      {AI_LABEL}
    </span>
  );
}

export function Section({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="rounded-xl border border-line bg-panel">
      <header className="flex items-baseline justify-between gap-3 border-b border-line px-4 py-2.5">
        <h2 className="text-[15px] font-bold">{title}</h2>
        {aside}
      </header>
      <div className="px-4 py-3">{children}</div>
    </section>
  );
}

export function Button({
  children, onClick, kind = "primary", disabled,
}: { children: ReactNode; onClick: () => void; kind?: keyof typeof BUTTON_KIND; disabled?: boolean }) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      className={`min-h-10 rounded-lg border px-3.5 py-2 text-sm font-bold transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${BUTTON_KIND[kind]}`}
    >
      {children}
    </button>
  );
}
