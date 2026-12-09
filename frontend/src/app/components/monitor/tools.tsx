"use client";

import { useEffect, useState } from "react";
import { analyzeText, dirColor, getDrivers, pct, simulate, type DriverInfo, type SignalEvent, type SimResult } from "@/lib/signals";
import { Panel } from "./ui";

export function Simulator() {
  const [drivers, setDrivers] = useState<DriverInfo[]>([]);
  const [driver, setDriver] = useState("crude_oil");
  const [move, setMove] = useState(5);
  const [res, setRes] = useState<SimResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    getDrivers().then(setDrivers).catch(() => {});
  }, []);
  const d = drivers.find((x) => x.id === driver);

  const run = async (m = move) => {
    setBusy(true);
    setErr(null);
    try {
      setRes(await simulate(driver, d && !d.proxy ? Math.sign(m) || 1 : m));
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Panel title="What-if Simulator">
      <div className="p-3 space-y-2">
        <div className="flex gap-2 items-center flex-wrap">
          <select value={driver} onChange={(e) => { setDriver(e.target.value); setRes(null); }} className="!py-1 !text-[11px] flex-1 min-w-[160px]">
            {drivers.map((x) => <option key={x.id} value={x.id}>{x.name}{x.proxy_label ? ` (${x.proxy_label})` : ""}</option>)}
          </select>
          {d?.proxy ? (
            <>
              <input type="number" value={move} step={1} onChange={(e) => setMove(parseFloat(e.target.value) || 0)} className="!py-1 !text-[11px] w-16" />
              <span className="text-[10px] text-fg-dim">% move in {d.proxy_label}</span>
            </>
          ) : (
            <div className="flex gap-1">
              <button onClick={() => { setMove(1); run(1); }} className="text-[10px] px-2 py-1 rounded border border-[#2e3140] hover:bg-[#1a1e2c]">{d?.up_label || "up"}</button>
              {d?.down_label && <button onClick={() => { setMove(-1); run(-1); }} className="text-[10px] px-2 py-1 rounded border border-[#2e3140] hover:bg-[#1a1e2c]">{d.down_label}</button>}
            </div>
          )}
          {d?.proxy && (
            <button onClick={() => run()} disabled={busy} className="text-[10px] px-3 py-1 rounded bg-accent-blue/20 border border-accent-blue/40 text-accent-blue">
              {busy ? "…" : "Run"}
            </button>
          )}
        </div>
        {err && <div className="text-[10px] text-accent-red">{err}</div>}
        {res && (
          <div>
            <div className="text-[10px] text-fg-dim font-mono mb-1">{res.chain.slice(1).join("  ·  ")}</div>
            <div className="grid grid-cols-2 gap-x-3">
              {res.signals.slice(0, 16).map((s) => (
                <div key={s.ticker} className="flex items-center gap-2 text-[10px] py-0.5 border-b border-[#171a25]" title={s.why}>
                  <span className="font-mono font-semibold w-24 truncate" style={{ color: dirColor(s.direction) }}>
                    {s.direction > 0 ? "▲" : "▼"} {s.ticker}
                  </span>
                  <span className="font-mono ml-auto" style={{ color: s.implied_move_pct != null ? dirColor(s.implied_move_pct) : "#4a4e5a" }}>
                    {s.implied_move_pct != null ? pct(s.implied_move_pct, 1) : s.beta ? `β ${s.beta.beta.toFixed(2)}` : `w ${s.score.toFixed(2)}`}
                  </span>
                </div>
              ))}
            </div>
            <p className="text-[9px] text-fg-faint mt-1">
              {res.proxy ? "Implied moves = 1-year daily beta to the proxy × your move. Only shown where the relationship is statistically significant." : "Event driver: ranked by curated sensitivity weight."}
            </p>
          </div>
        )}
      </div>
    </Panel>
  );
}

export function AnalyzePanel({ onResult }: { onResult?: (e: SignalEvent[]) => void }) {
  const [text, setText] = useState("");
  const [res, setRes] = useState<{ events: SignalEvent[]; note: string | null } | null>(null);
  const [busy, setBusy] = useState(false);

  const go = async () => {
    if (text.trim().length < 10) return;
    setBusy(true);
    try {
      const r = await analyzeText(text);
      setRes(r);
      onResult?.(r.events);
    } catch (e: any) {
      setRes({ events: [], note: e.message });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Panel title="Analyze any tweet / statement">
      <div className="p-3 space-y-2">
        <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3}
          placeholder='Paste a tweet, headline or government statement… e.g. "Cabinet approves ₹1 lakh crore railway capex"'
          className="w-full !text-[11px] resize-none" />
        <button onClick={go} disabled={busy} className="text-[10px] px-3 py-1 rounded bg-accent-cyan/15 border border-accent-cyan/40 text-accent-cyan">
          {busy ? "Analyzing…" : "Get signal"}
        </button>
        {res?.note && <div className="text-[10px] text-fg-dim">{res.note}</div>}
        {res?.events.map((e) => (
          <div key={e.id} className="border-t border-[#171a25] pt-1.5">
            <div className="text-[11px] font-semibold">{e.label}</div>
            <div className="text-[10px] text-fg-dim font-mono">{e.chain.slice(1).join(" · ")}</div>
            <div className="flex flex-wrap gap-2 mt-1">
              {e.signals.slice(0, 12).map((s) => (
                <span key={s.ticker} className="text-[10px] font-mono font-semibold" style={{ color: dirColor(s.direction) }} title={s.why}>
                  {s.direction > 0 ? "▲" : "▼"}{s.ticker}
                </span>
              ))}
            </div>
          </div>
        ))}
      </div>
    </Panel>
  );
}
