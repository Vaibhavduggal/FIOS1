"use client";

import { useEffect, useState } from "react";
import { AMBER, GREEN, RED, getOutlook, getOutlookCheck, pct, type Commodity, type CommodityCheck, type CommodityCheckReport,
  type CommodityHorizon, type Outlook } from "@/lib/signals";
import { Panel } from "./ui";

const callColor = (c: string) => (c === "UP" ? GREEN : c === "DOWN" ? RED : AMBER);

function Bar({ label, v }: { label: string; v: number }) {
  const w = Math.min(50, Math.abs(v) * 50);
  return (
    <div className="flex items-center gap-2 text-[9px] font-mono">
      <span className="w-16 text-fg-dim">{label}</span>
      <div className="relative flex-1 h-1.5 bg-[#171a25] rounded">
        <div className="absolute top-0 h-1.5 rounded" style={{ left: v >= 0 ? "50%" : `${50 - w}%`, width: `${w}%`, background: v >= 0 ? GREEN : RED }} />
        <div className="absolute top-[-2px] left-1/2 w-px h-2.5 bg-[#3a3f55]" />
      </div>
      <span className="w-10 text-right" style={{ color: v > 0.05 ? GREEN : v < -0.05 ? RED : undefined }}>{v > 0 ? "+" : ""}{v.toFixed(2)}</span>
    </div>
  );
}

function LiveRecord({ k }: { k?: CommodityCheck }) {
  if (!k) return null;
  const l = k.live, c = k.live_challenger;
  return (
    <div className="text-[8px] font-mono text-fg-dim" title="Every evening's forecast is checked against the real price after 5 / 20 trading days. The challenger learns from the misses and replaces the forecast only once its own live record is better.">
      {l && l.n > 0
        ? <>live: {l.calls ? `${Math.round((l.hit || 0) * 100)}% right of ${l.calls} calls` : `${l.n} checked, no calls`} · score {l.brier?.toFixed(3)} (coin 0.250)</>
        : <>live check: starts after the first forecasts settle</>}
      {k.p_challenger != null && <div>learner {Math.round(k.p_challenger * 100)}% up{c && c.n > 0 ? ` · its score ${c.brier?.toFixed(3)}` : ""}
        {k.promoted ? <span style={{ color: GREEN }}> · now in charge</span> : <span> · in testing</span>}</div>}
    </div>
  );
}

function Horizon({ h, o, k }: { h: string; o: CommodityHorizon; k?: CommodityCheck }) {
  const tested = !!o.proven;
  const rec = o.record?.model;
  const names: Record<string, string> = { news: "news", momentum: "trend", macro: "dollar/yields", physical: "satellite" };
  return (
    <div className="flex-1 rounded border border-[#1f2230] px-2 py-1">
      <div className="text-[8px] text-fg-dim">{h === "5" ? "NEXT WEEK (5 days)" : "NEXT MONTH (20 days)"}</div>
      <div className="flex items-baseline gap-2">
        <span className="text-[15px] font-bold font-mono" style={{ color: tested ? callColor(o.call) : "#6b7085" }}
          title={tested ? "" : "Not proven in the backtest: a lean, not a signal"}>{o.call}{!tested && <span className="text-[9px] font-normal"> (lean)</span>}</span>
        <span className="text-[10px] font-mono">{Math.round(o.p_up * 100)}% up</span>
      </div>
      <div className="text-[9px] text-fg-dim font-mono">
        model {Math.round(o.p_rule * 100)}%{o.p_jev != null && <> · Jev {Math.round(o.p_jev * 100)}%</>}
      </div>
      <div className="text-[9px] font-mono" style={{ color: tested ? GREEN : AMBER }}
        title={rec?.n ? `Backtest on unseen months: ${rec.n} days, direction right ${Math.round((rec.hit || 0) * 100)}%` : ""}>
        {tested ? "held up in backtest" : "not proven in backtest"}{rec?.n ? ` · ${Math.round((rec.hit || 0) * 100)}% right (${rec.n}d)` : ""}
      </div>
      {o.inputs && o.inputs.length > 0 && <div className="text-[8px] text-fg-dim">uses: {o.inputs.map((i) => names[i] || i).join(", ")}</div>}
      <LiveRecord k={k} />
    </div>
  );
}

function Card({ c, big }: { c: Commodity; big?: boolean }) {
  const f = c.features;
  const dir5 = c.outlook["5"].call;
  return (
    <div className={`px-3 py-2 border-b border-[#171a25] ${big ? "bg-[#14120a]" : ""}`}>
      <div className="flex items-center gap-2">
        <span className={`font-bold text-fg ${big ? "text-[14px]" : "text-[11px]"}`} style={big ? { color: "#f5c542" } : undefined}>{c.name}</span>
        <span className="font-mono text-[11px]">{c.price.toLocaleString()}</span>
        {f.ret5 != null && <span className="font-mono text-[9px]" style={{ color: (f.ret5 || 0) >= 0 ? GREEN : RED }}>5d {pct((f.ret5 || 0) * 100)}</span>}
        {f.ret20 != null && <span className="font-mono text-[9px]" style={{ color: (f.ret20 || 0) >= 0 ? GREEN : RED }}>20d {pct((f.ret20 || 0) * 100)}</span>}
      </div>
      <div className="mt-1 flex gap-2"><Horizon h="5" o={c.outlook["5"]} k={c.check?.["5"]} /><Horizon h="20" o={c.outlook["20"]} k={c.check?.["20"]} /></div>
      <div className="mt-1.5 space-y-0.5">
        <Bar label="World news" v={f.news} />
        <Bar label="Momentum" v={f.momentum} />
        <Bar label="Dollar/yields" v={f.macro} />
        {f.physical_change != null && <Bar label="Satellite" v={f.physical} />}
      </div>
      {big && f.why.length > 0 && (
        <div className="mt-1 text-[9px] text-fg-muted">
          {f.why.slice(0, 3).map((w, i) => (
            <div key={i} className="truncate"><span style={{ color: w.push > 0 ? GREEN : RED }}>{w.push > 0 ? "▲" : "▼"}</span> {w.label}: “{w.headlines[0]}”</div>
          ))}
        </div>
      )}
      {c.stocks.length > 0 && (
        <div className="mt-1 flex flex-wrap gap-x-2 text-[9px] font-mono">
          <span className="text-fg-dim">if {c.name.toLowerCase()} goes {dir5 === "DOWN" ? "down" : "up"}:</span>
          {c.stocks.filter((s) => !s.index).slice(0, 10).map((s) => {
            const d = s.sign * (dir5 === "DOWN" ? -1 : 1);
            return <span key={s.ticker} title={s.why} style={{ color: d > 0 ? GREEN : RED }}>{s.ticker} {d > 0 ? "▲" : "▼"}</span>;
          })}
        </div>
      )}
    </div>
  );
}

const INPUT_NAMES: Record<string, string> = { news: "news", momentum: "trend", macro: "dollar/yields", physical: "satellite", jev: "Jev" };

function CheckSection({ r }: { r: CommodityCheckReport }) {
  return (
    <div>
      <div className="px-3 pt-3 pb-1 text-[10px] uppercase tracking-[0.12em] text-fg-muted">Was FIOS right? · forecasts checked against real prices</div>
      <div className="px-3 pb-1 text-[9px] text-fg-dim">
        {r.recorded_days} evenings recorded · {r.pending} waiting for their 5 / 20 days to pass. {r.how}
      </div>
      {r.recent.length === 0 && <div className="px-3 py-1 text-[9px] text-fg-dim">No forecast has reached its date yet: the first week calls are scored 5 trading days after the first evening.</div>}
      {r.recent.slice(0, 12).map((x, i) => (
        <div key={i} className="px-3 py-1 border-b border-[#171a25] text-[9px]">
          <span className="font-mono" style={{ color: x.hit == null ? AMBER : x.hit ? GREEN : RED }}>{x.hit == null ? "–" : x.hit ? "✓" : "✗"}</span>{" "}
          <span className="font-mono text-fg-dim">{x.day} · {x.h === "5" ? "week" : "month"}</span>{" "}
          <span className="text-fg-muted">{x.text}</span>
        </div>
      ))}
      <div className="px-3 pt-2 pb-1 text-[9px] text-fg-dim">How often each input pointed the right way (last year + live, next-week calls):</div>
      {r.summary.filter((s) => s.h === "5").map((s) => (
        <div key={s.key} className="px-3 py-0.5 flex flex-wrap gap-x-2 text-[9px] font-mono">
          <span className="w-12 text-fg">{s.key}</span>
          {Object.entries(s.inputs).filter(([, v]) => v.n >= 10 && v.right != null).map(([k, v]) => (
            <span key={k} style={{ color: (v.right || 0) >= 0.55 ? GREEN : (v.right || 0) <= 0.45 ? RED : undefined }}>{INPUT_NAMES[k] || k} {Math.round((v.right || 0) * 100)}%</span>
          ))}
        </div>
      ))}
    </div>
  );
}

export function CommoditiesPanel() {
  const [d, setD] = useState<Outlook | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [chk, setChk] = useState<CommodityCheckReport | null>(null);
  useEffect(() => {
    const load = () => {
      getOutlook().then((x) => { setD(x); setErr(null); }).catch((e) => setErr(String(e)));
      getOutlookCheck().then(setChk).catch(() => setChk(null));
    };
    load(); const t = setInterval(load, 600_000); return () => clearInterval(t);
  }, []);
  const gold = d?.commodities.find((c) => c.id === "GOLD");
  const rest = d?.commodities.filter((c) => c.id !== "GOLD") || [];
  const flows = d ? ["gulf_inside", "gulf_bypass", "russia", "us", "world_supply", "india_imports"].map((k) => [k, d.flows[k]] as const).filter(([, v]) => v) : [];
  return (
    <Panel title="Gold & commodities outlook">
      {!d && !err && <div className="p-4 text-[11px] text-fg-dim">Reading news, satellites and markets…</div>}
      {err && <div className="p-4 text-[11px]" style={{ color: RED }}>{err}</div>}
      {d && (
        <div className="flex-1 min-h-0 overflow-y-auto">
          {gold && <Card c={gold} big />}
          {rest.map((c) => <Card key={c.id} c={c} />)}
          {chk && <CheckSection r={chk} />}
          <div className="px-3 pt-3 pb-1 text-[10px] uppercase tracking-[0.12em] text-fg-muted">Oil leaving terminals · satellite ship tracking (tonnes/day)</div>
          {flows.map(([k, v]) => (
            <div key={k} className="px-3 py-0.5 border-b border-[#171a25] flex gap-2 text-[9px] font-mono">
              <span className="truncate text-fg">{v!.label}</span>
              <span className="ml-auto">{Math.round(v!.last7_t / 1000)}k</span>
              {v!.change != null && <span style={{ color: v!.change < -0.15 ? RED : v!.change > 0.15 ? GREEN : undefined }}>vs 90d {pct(v!.change * 100)}</span>}
              {v!.yoy != null && <span className="text-fg-dim">vs yr {pct(v!.yoy * 100)}</span>}
            </div>
          ))}
          <div className="px-3 py-2 text-[9px] text-fg-dim">
            Satellites measure physical supply (oil actually shipped); prices come from markets. Jev reads all inputs as one picture.
            Inputs that did not hold up in the backtest get little weight.
          </div>
        </div>
      )}
    </Panel>
  );
}
