"use client";

import { useEffect, useRef, useState } from "react";
import {
  GREEN, ago, dirColor, eventBias, pct, type BoardRow, type Headline, type IndexRow, type MacroRow, type SignalEvent,
} from "@/lib/signals";
import { Arrow, Panel, Pill, Sparkline, StrengthBar } from "./ui";

const CATEGORY_COLOR: Record<string, string> = {
  geopolitics: "#ef4444", commodity: "#f59e0b", fx: "#22d3ee", rates: "#a78bfa", macro: "#3b82f6",
  trade: "#fb923c", weather: "#38bdf8", disaster: "#f43f5e", policy: "#22c55e", regulation: "#eab308",
  politics: "#c084fc", security: "#dc2626", company: "#94a3b8",
};

// ───────────────────────── Signal feed ─────────────────────────
export function SignalFeed({ events, selectedId, onSelect, newIds }: {
  events: SignalEvent[]; selectedId: string | null; onSelect: (id: string) => void; newIds: Set<string>;
}) {
  const [cat, setCat] = useState<string>("all");
  const [latest, setLatest] = useState(false);
  // report counts per story when the page loaded / last changed, to show "+N new" on each card
  const seen = useRef<Map<string, number>>(new Map());
  const [base, setBase] = useState<Map<string, number>>(new Map());
  useEffect(() => {
    let changed = false;
    for (const e of events) if (!seen.current.has(e.id)) { seen.current.set(e.id, e.n_items); changed = true; }
    if (changed) setBase(new Map(seen.current));
  }, [events]);
  const cats = ["all", ...Array.from(new Set(events.map((e) => e.category)))];
  const byCat = cat === "all" ? events : events.filter((e) => e.category === cat);
  const shown = latest ? [...byCat].sort((a, b) => (b.last_seen || "").localeCompare(a.last_seen || "")) : byCat;
  return (
    <Panel title="Signal Feed" count={shown.length} live
      right={
        <span className="flex items-center gap-1">
          <button onClick={() => setLatest(!latest)} title="Order stories by importance or by their newest report"
            className="px-1 h-5 text-[9px] uppercase rounded border border-[#262a38] bg-[#151824] text-fg-dim">
            {latest ? "latest" : "top"}
          </button>
          <select value={cat} onChange={(e) => setCat(e.target.value)}
            className="!py-0 !px-1 !text-[10px] !rounded h-5 bg-[#151824] border-[#262a38]">
            {cats.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
        </span>
      }>
      {shown.length === 0 && <Empty text="Waiting for market-moving events… (first GDELT + news sweep takes ~30s)" />}
      {shown.map((e) => {
        const bias = eventBias(e);
        const up = e.signals.filter((s) => s.direction > 0).slice(0, 4);
        const down = e.signals.filter((s) => s.direction < 0).slice(0, 4);
        return (
          <button key={e.id} onClick={() => onSelect(e.id)}
            className={`w-full text-left px-3 py-2 border-b border-[#171a25] hover:bg-[#141826] transition-colors ${
              selectedId === e.id ? "bg-[#151a2a]" : ""} ${newIds.has(e.id) ? "animate-pulse" : ""}`}>
            <div className="flex items-center gap-2 mb-1">
              <span className="w-1 self-stretch rounded" style={{ background: dirColor(bias) }} />
              <Pill color={CATEGORY_COLOR[e.category] || "#6b7080"}>{e.category}</Pill>
              <span className="text-[11px] font-semibold text-fg truncate">{e.label}</span>
              <span className="ml-auto text-[10px] font-mono text-fg-dim shrink-0"
                title={`Story first reported ${ago(e.first_seen)} ago; newest of its ${e.n_items} reports ${ago(e.last_seen)} ago. The headline is the story's lead report, not the newest one.`}>
                {ago(e.first_seen)} old · new report {ago(e.last_seen)}
              </span>
            </div>
            {(() => {
              const newest = e.items?.[0];
              const added = e.n_items - (base.get(e.id) ?? e.n_items);
              return (
                <div className="text-[11px] text-fg-muted leading-snug line-clamp-2 pl-3">
                  {added > 0 && <span className="mr-1 px-1 rounded text-[9px] font-mono" style={{ color: GREEN, border: `1px solid ${GREEN}66` }}>+{added} new</span>}
                  {newest && newest.title !== e.title
                    ? <><span className="text-fg-dim text-[9px] font-mono mr-1">{ago(newest.published)}</span>{newest.title}</>
                    : e.title}
                </div>
              );
            })()}
            <div className="flex items-center gap-2 mt-1.5 pl-3 flex-wrap">
              {up.map((s) => <Ticker key={s.ticker} t={s.ticker} d={1} />)}
              {down.map((s) => <Ticker key={s.ticker} t={s.ticker} d={-1} />)}
              <span className="ml-auto flex items-center gap-1.5 text-[9px] font-mono text-fg-dim">
                <StrengthBar value={e.intensity} d={bias} w={36} />
                {Math.round(e.confidence * 100)}% · {e.sources}src
              </span>
            </div>
          </button>
        );
      })}
    </Panel>
  );
}

function Ticker({ t, d }: { t: string; d: number }) {
  return (
    <span className="text-[10px] font-mono font-semibold" style={{ color: dirColor(d) }}>
      {d > 0 ? "▲" : "▼"}{t}
    </span>
  );
}

// ───────────────────────── Event detail ─────────────────────────
export function EventDetail({ e, onClose }: { e: SignalEvent; onClose: () => void }) {
  const bias = eventBias(e);
  return (
    <Panel title="Event Intelligence" right={<button onClick={onClose} className="text-fg-dim hover:text-fg text-xs">✕ close</button>}>
      <div className="p-3 space-y-3">
        <div>
          <div className="flex items-center gap-2 mb-1">
            <Pill color={CATEGORY_COLOR[e.category]}>{e.category}</Pill>
            <span className="text-[11px] font-semibold" style={{ color: dirColor(bias) }}>{e.label}</span>
          </div>
          <h3 className="text-sm font-semibold leading-snug">{e.title}</h3>
          <div className="text-[10px] font-mono text-fg-dim mt-1">
            first seen {ago(e.first_seen)} ago · {e.n_items} reports · {e.sources} publishers
            {e.tone != null && ` · tone ${e.tone}`}
          </div>
          {e.brief && <p className="mt-2 text-[11px] text-fg-muted border-l-2 border-accent-cyan pl-2">{e.brief}</p>}
        </div>

        <Section title="Causal chain">
          <ol className="space-y-1">
            {e.chain.slice(1).map((c, i) => (
              <li key={i} className="text-[11px] text-fg-muted font-mono">
                <span className="text-fg-dim mr-1">{i + 1}.</span>{c}
              </li>
            ))}
          </ol>
        </Section>

        <Section title="Confidence (measured, not AI-guessed)">
          <div className="grid grid-cols-2 gap-x-4 gap-y-1">
            {Object.entries(e.confidence_parts).map(([k, v]) => (
              <div key={k} className="flex items-center justify-between text-[10px]">
                <span className="text-fg-dim">{k.replace(/_/g, " ")}</span>
                <span className="font-mono text-fg-muted">{k === "publishers" ? v : `${Math.round(v * 100)}%`}</span>
              </div>
            ))}
          </div>
          <div className="mt-1 text-[10px] text-fg-dim">
            intensity <b className="text-fg-muted">{Math.round(e.intensity * 100)}</b> · confidence <b className="text-fg-muted">{Math.round(e.confidence * 100)}%</b>
          </div>
        </Section>

        {e.indices.length > 0 && (
          <Section title="Indices">
            <div className="flex flex-wrap gap-2">
              {e.indices.map((i) => (
                <span key={i.symbol} className="text-[10px] font-mono" title={i.why}>
                  <Arrow d={i.direction} /> {i.name}
                </span>
              ))}
            </div>
          </Section>
        )}

        <Section title={`Affected stocks (${e.signals.length})`}>
          <table className="dense w-full text-[10px]">
            <thead className="text-fg-dim">
              <tr><th className="text-left font-normal">Stock</th><th className="text-left font-normal">Why</th>
                <th className="text-right font-normal">Hist. β</th><th className="text-right font-normal">Implied</th></tr>
            </thead>
            <tbody>
              {e.signals.map((s) => (
                <tr key={s.ticker} className="border-t border-[#171a25] align-top">
                  <td className="py-1 pr-2 font-mono font-semibold whitespace-nowrap" style={{ color: dirColor(s.direction) }}>
                    {s.direction > 0 ? "▲" : "▼"} {s.ticker}
                    <div className="text-fg-dim font-sans font-normal">{s.kind}</div>
                  </td>
                  <td className="py-1 pr-2 text-fg-muted">
                    {s.why}
                    {s.flags.includes("history_disagrees") && <div className="text-accent-amber">⚠ price history disagrees with this link</div>}
                  </td>
                  <td className="py-1 text-right font-mono text-fg-dim whitespace-nowrap"
                    title={s.beta ? `${s.beta.proxy_label}: corr ${s.beta.corr}, n=${s.beta.n}, t=${s.beta.t}` : "not computed yet"}>
                    {s.beta ? s.beta.beta.toFixed(2) : "—"}
                  </td>
                  <td className="py-1 text-right font-mono whitespace-nowrap" title={s.implied_basis}
                    style={{ color: s.implied_move_pct != null ? dirColor(s.implied_move_pct) : undefined }}>
                    {s.implied_move_pct != null ? pct(s.implied_move_pct) : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>

        <Section title="Evidence">
          <ul className="space-y-1.5">
            {e.items.map((it, i) => (
              <li key={i} className="text-[11px]">
                <a href={it.url} target="_blank" rel="noopener noreferrer" className="text-fg hover:text-accent-cyan">{it.title}</a>
                <div className="text-[9px] text-fg-dim font-mono">
                  {it.publisher} · {it.source} · {ago(it.published)} · cred {Math.round(it.credibility * 100)}%
                </div>
              </li>
            ))}
          </ul>
        </Section>
        <p className="text-[9px] text-fg-faint">Decision support only — not investment advice. Links come from FIOS's curated driver map; the AI never invents them.</p>
      </div>
    </Panel>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="text-[9px] uppercase tracking-[0.14em] text-fg-dim mb-1">{title}</div>
      {children}
    </div>
  );
}

// ───────────────────────── Stock radar ─────────────────────────
export function StockRadar({ rows, onPick, onSimulate }: { rows: BoardRow[]; onPick: (eventId: string) => void; onSimulate?: (ticker: string) => void }) {
  const [filter, setFilter] = useState<"all" | "bullish" | "bearish">("all");
  const shown = filter === "all" ? rows : rows.filter((r) => r.bias === filter);
  return (
    <Panel title="Stock Radar" count={shown.length} live
      right={
        <div className="flex gap-1">
          {(["all", "bullish", "bearish"] as const).map((f) => (
            <button key={f} onClick={() => setFilter(f)}
              className={`text-[9px] uppercase px-1.5 rounded ${filter === f ? "bg-[#232838] text-fg" : "text-fg-dim"}`}>{f}</button>
          ))}
        </div>
      }>
      <table className="dense w-full text-[11px]">
        <thead className="sticky top-0 bg-[#0d0f16] text-[9px] uppercase tracking-wider text-fg-dim">
          <tr>
            <th className="text-left font-normal px-3 py-1">Stock</th>
            <th className="text-left font-normal">Signal</th>
            <th className="text-right font-normal" title="Move implied by TODAY's actual driver moves (e.g. Brent %) × the stock's 1-year beta">Implied today</th>
            <th className="text-right font-normal">Price</th>
            <th className="text-right font-normal pr-3">Since event</th>
          </tr>
        </thead>
        <tbody>
          {shown.length === 0 && <tr><td colSpan={5}><Empty text="No stock signals yet" /></td></tr>}
          {shown.map((r) => {
            const d = r.net > 0 ? 1 : -1;
            return (
              <tr key={r.ticker} onClick={() => onPick(r.events[0].event_id)}
                className="border-t border-[#171a25] hover:bg-[#141826] cursor-pointer" title={r.events.map((e) => `${e.direction > 0 ? "▲" : "▼"} ${e.label}: ${e.why}`).join("\n")}>
                <td className="px-3 py-1">
                  <div className="font-mono font-semibold" style={{ color: dirColor(d) }}>
                    {d > 0 ? "▲" : "▼"} {r.ticker} {r.conflicted && <span className="text-accent-amber" title="Conflicting signals">⇅</span>}
                    {onSimulate && (
                      <button onClick={(e) => { e.stopPropagation(); onSimulate(r.ticker); }}
                        className="ml-1 text-[8px] font-normal px-1 rounded border border-[#2e3140] text-fg-dim hover:text-fg align-middle"
                        title="Monte Carlo: buy/sell odds, range and trade plan">MC</button>
                    )}
                  </div>
                  <div className="text-[9px] text-fg-dim truncate max-w-[150px]">{r.events[0]?.label}</div>
                </td>
                <td><StrengthBar value={Math.min(1, Math.abs(r.net))} d={d} /></td>
                <td className="text-right font-mono" style={{ color: r.implied_move_pct != null ? dirColor(r.implied_move_pct) : undefined }}>
                  {r.implied_move_pct != null ? pct(r.implied_move_pct, 1) : "—"}
                </td>
                <td className="text-right font-mono whitespace-nowrap">
                  {r.price != null ? (
                    <>
                      <Sparkline data={r.spark} w={36} h={12} />{" "}
                      <span className="text-fg-muted">{r.price.toFixed(1)}</span>{" "}
                      <span style={{ color: dirColor(r.change_pct || 0) }}>{pct(r.change_pct, 1)}</span>
                    </>
                  ) : <span className="text-fg-faint">…</span>}
                </td>
                <td className="text-right font-mono pr-3 whitespace-nowrap">
                  {r.reaction_pct != null ? (
                    <span style={{ color: r.reaction === "confirming" ? "#22c55e" : r.reaction === "against" ? "#ef4444" : "#6b7080" }}>
                      {pct(r.reaction_pct, 1)} {r.reaction === "confirming" ? "✓" : r.reaction === "against" ? "✗" : ""}
                    </span>
                  ) : <span className="text-fg-faint">—</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Panel>
  );
}

// ───────────────────────── Live news ─────────────────────────
export function NewsFeed({ items, checkedAt }: { items: Headline[]; checkedAt?: string | null }) {
  const [onlyRelevant, setOnlyRelevant] = useState(false);
  const sorted = [...items].sort((a, b) => (b.published || "").localeCompare(a.published || ""));
  const shown = onlyRelevant ? sorted.filter((h) => h.drivers.length) : sorted;
  return (
    <Panel title="Live Wire" count={shown.length} live
      right={
        <label className="flex items-center gap-1 text-[9px] uppercase text-fg-dim cursor-pointer">
          {checkedAt && <span className="normal-case mr-1" title="Publisher feeds are re-checked every 15 seconds">checked {ago(checkedAt)} ago</span>}
          <input type="checkbox" checked={onlyRelevant} onChange={(e) => setOnlyRelevant(e.target.checked)} className="!p-0 w-3 h-3" />
          market-moving
        </label>
      }>
      {shown.length === 0 && <Empty text="Connecting to news wires…" />}
      {shown.map((h, i) => (
        <a key={`${h.url}-${i}`} href={h.url} target="_blank" rel="noopener noreferrer"
          className="block px-3 py-1.5 border-b border-[#171a25] hover:bg-[#141826]">
          <div className="flex items-center gap-2 text-[9px] font-mono text-fg-dim">
            <span className={h.source === "gdelt_gkg" ? "text-accent-purple" : h.source === "x" ? "text-fg" : "text-accent-cyan"}>
              {h.source === "gdelt_gkg" ? "GDELT" : h.source === "x" ? "X" : "NEWS"}
            </span>
            <span className="truncate">{h.publisher}</span>
            <span className="ml-auto">{ago(h.published)}</span>
          </div>
          <div className="text-[11px] text-fg-muted leading-snug">{h.title}</div>
          {h.drivers.length > 0 && (
            <div className="flex gap-1 mt-0.5 flex-wrap">
              {h.drivers.slice(0, 3).map((d) => (
                <span key={d} className="text-[8px] font-mono uppercase text-accent-amber">#{d.replace("company:", "")}</span>
              ))}
            </div>
          )}
        </a>
      ))}
    </Panel>
  );
}

// ───────────────────────── Markets ─────────────────────────
export function MarketsPanel({ indices, macro }: { indices: IndexRow[]; macro: MacroRow[] }) {
  return (
    <Panel title="Markets" live>
      <div className="px-3 py-1 text-[9px] uppercase tracking-wider text-fg-dim">India · FIOS bias</div>
      {indices.map((i) => (
        <Row key={i.symbol} label={i.name} price={i.price} chg={i.change_pct} spark={i.spark}
          tag={i.bias !== "neutral" ? <Arrow d={i.bias === "bullish" ? 1 : -1} className="text-[9px]" /> : null} />
      ))}
      <div className="px-3 py-1 mt-1 text-[9px] uppercase tracking-wider text-fg-dim border-t border-[#171a25]">Global drivers</div>
      {macro.map((m) => <Row key={m.id} label={m.label} price={m.price} chg={m.change_pct} spark={m.spark} />)}
    </Panel>
  );
}

function Row({ label, price, chg, spark, tag }: { label: string; price?: number; chg?: number | null; spark?: number[]; tag?: React.ReactNode }) {
  return (
    <div className="flex items-center gap-2 px-3 py-[3px] text-[11px]">
      <span className="w-3">{tag}</span>
      <span className="text-fg-muted truncate flex-1">{label}</span>
      <Sparkline data={spark} w={44} h={12} />
      <span className="font-mono text-fg w-[70px] text-right">{price != null ? price.toLocaleString("en-IN", { maximumFractionDigits: 2 }) : "—"}</span>
      <span className="font-mono w-[52px] text-right" style={{ color: dirColor(chg || 0) }}>{pct(chg)}</span>
    </div>
  );
}

export function Empty({ text }: { text: string }) {
  return <div className="p-4 text-center text-[11px] text-fg-dim">{text}</div>;
}
