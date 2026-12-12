"use client";

import type { ReactNode } from "react";
import { GREEN, RED, dirColor } from "@/lib/signals";

export function Panel({
  title, count, right, children, className = "", live = false, bodyClass = "",
}: {
  title: string; count?: number | string; right?: ReactNode; children: ReactNode;
  className?: string; live?: boolean; bodyClass?: string;
}) {
  return (
    <section className={`flex flex-col min-h-0 bg-[#0d0f16] border border-[#1f2230] rounded-md overflow-hidden ${className}`}>
      <header className="flex items-center gap-2 px-3 h-8 shrink-0 border-b border-[#1f2230] bg-[#10131c]">
        {live && <span className="w-1.5 h-1.5 rounded-full bg-accent-green animate-pulse" />}
        <h2 className="text-[10px] font-semibold tracking-[0.12em] uppercase text-fg-muted">{title}</h2>
        {count != null && <span className="text-[10px] font-mono text-fg-dim">{count}</span>}
        <div className="ml-auto flex items-center gap-2">{right}</div>
      </header>
      <div className={`flex-1 min-h-0 overflow-y-auto ${bodyClass}`}>{children}</div>
    </section>
  );
}

export function Sparkline({ data, w = 64, h = 18, color }: { data?: number[]; w?: number; h?: number; color?: string }) {
  if (!data || data.length < 2) return <span className="inline-block" style={{ width: w, height: h }} />;
  const min = Math.min(...data);
  const max = Math.max(...data);
  const span = max - min || 1;
  const pts = data.map((v, i) => `${(i / (data.length - 1)) * w},${h - ((v - min) / span) * (h - 2) - 1}`).join(" ");
  const c = color || (data[data.length - 1] >= data[0] ? GREEN : RED);
  return (
    <svg width={w} height={h} className="inline-block align-middle" aria-hidden>
      <polyline points={pts} fill="none" stroke={c} strokeWidth="1.2" />
    </svg>
  );
}

export function Arrow({ d, className = "" }: { d: number; className?: string }) {
  return (
    <span className={`font-mono ${className}`} style={{ color: dirColor(d) }}>
      {d > 0 ? "▲" : d < 0 ? "▼" : "◆"}
    </span>
  );
}

export function StrengthBar({ value, d, w = 48 }: { value: number; d: number; w?: number }) {
  const v = Math.max(0, Math.min(1, value));
  return (
    <span className="inline-block h-1.5 rounded-full bg-[#1f2230] align-middle overflow-hidden" style={{ width: w }}>
      <span className="block h-full rounded-full" style={{ width: `${v * 100}%`, background: dirColor(d) }} />
    </span>
  );
}

export function Pill({ children, color = "#6b7080" }: { children: ReactNode; color?: string }) {
  return (
    <span
      className="inline-flex items-center px-1.5 py-[1px] rounded text-[9px] font-semibold uppercase tracking-wider border"
      style={{ color, borderColor: `${color}55`, background: `${color}14` }}
    >
      {children}
    </span>
  );
}

export function StatusDot({ ok }: { ok: boolean | null | undefined }) {
  const c = ok == null ? "#4a4e5a" : ok ? GREEN : RED;
  return <span className="inline-block w-1.5 h-1.5 rounded-full" style={{ background: c, boxShadow: ok ? `0 0 6px ${c}` : "none" }} />;
}

// SELL 1D book of an order: the old rule (market at the open) or the self-learning model (SELL LIMIT)
export function BookTag({ b }: { b?: "rule" | "learner" }) {
  if (!b) return null;
  const c = b === "rule" ? "#7aa2f7" : GREEN;
  return <span className="font-mono text-[8px] px-1 rounded" style={{ color: c, border: `1px solid ${c}88` }}
    title={b === "rule" ? "Old rule (this month's re-picked rule): market order in the pre-open auction" : "Self-learning model: SELL LIMIT order"}>
    {b === "rule" ? "RULE" : "MODEL"}</span>;
}
