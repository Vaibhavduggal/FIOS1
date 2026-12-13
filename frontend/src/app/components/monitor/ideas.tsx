"use client";

import { useCallback, useEffect, useState } from "react";
import { actionColor, getIdeas, getMonteCarlo, getTrackRecord, GREEN, RED, pct, type Idea, type TrackRecord } from "@/lib/signals";
import { Panel } from "./ui";

const HORIZONS = [1, 5, 20];
const FILTERS = ["all", "buy", "sell", "hold"] as const;

function ActionPill({ a, edge = true }: { a: string; edge?: boolean }) {
  // a call type that did not beat a coin flip on unseen data is shown grey: it is not a signal
  const c = edge ? actionColor(a) : "#6b7085";
  return (
    <span className="text-[9px] font-mono font-bold px-1.5 py-0.5 rounded whitespace-nowrap"
      title={edge ? undefined : "This kind of call did not beat a coin flip on data it never saw: no edge, not a signal"}
      style={{ color: c, background: `${c}1f`, border: `1px solid ${c}55` }}>{a}{edge ? "" : " · no edge"}</span>
  );
}

function TrackBadge({ t }: { t: Idea["track"] }) {
  if (!t) return null;
  if (t.verdict === "reliable")
    return <span className="text-[8px] font-mono" style={{ color: GREEN }} title={`Backtest: ${t.label} calls were right ${Math.round((t.hit || 0) * 100)}% of the time (${t.n} calls), avg ${pct(t.avg_pct)} vs Nifty`}>
      backtest {Math.round((t.hit || 0) * 100)}% ✓</span>;
  return <span className="text-[8px] font-mono text-fg-dim" title={t.verdict === "untested" ? "This horizon has not been backtested yet" : `Backtest: ${t.label} calls were right only ${Math.round((t.hit || 0) * 100)}% (${t.n} calls) - no proven edge yet`}>
    {t.verdict === "untested" ? "untested" : t.verdict === "paper" ? `paper ${Math.round((t.hit || 0) * 100)}%` : `coin flip or worse (${Math.round((t.hit || 0) * 100)}%)`}</span>;
}

function TrackStrip() {
  const [tr, setTr] = useState<TrackRecord | null>(null);
  useEffect(() => { getTrackRecord().then(setTr).catch(() => {}); }, []);
  if (!tr?.calls) return null;
  return (
    <div className="px-3 py-1.5 border-b border-[#171a25] text-[9px] font-mono text-fg-dim flex flex-wrap gap-x-3 gap-y-0.5"
      title={`Year-long walk-forward backtest on real NSE prices. Rules were chosen on the first 8 months; these numbers are the last 4 months (${tr.period[0]} to ${tr.period[1]}), which the rules never saw. Hit = beat the Nifty from the open, after costs.`}>
      <span className="text-fg-muted">Backtest (unseen 4 mo):</span>
      {Object.entries(tr.calls).map(([k, v]) => (
        <span key={k} style={{ color: v.verdict === "reliable" ? GREEN : undefined }}>
          {k} {Math.round(v.hit * 100)}% <span className="text-fg-dim">({v.n})</span>
        </span>
      ))}
    </div>
  );
}

function OddsBar({ p }: { p: number }) {
  return (
    <div className="flex items-center gap-1.5">
      <div className="relative w-14 h-1.5 rounded bg-[#1d2130] overflow-hidden">
        <div className="absolute inset-y-0 left-0" style={{ width: `${p * 100}%`, background: p >= 0.5 ? GREEN : RED }} />
        <div className="absolute inset-y-0 left-1/2 w-px bg-[#59607a]" />
      </div>
      <span className="font-mono tabular-nums">{Math.round(p * 100)}%</span>
    </div>
  );
}

export function TradeIdeas({ onOpen }: { onOpen: (ticker: string, horizon: number) => void }) {
  const [h, setH] = useState(5);
  const [rows, setRows] = useState<Idea[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [f, setF] = useState<(typeof FILTERS)[number]>("all");
  const [q, setQ] = useState("");

  const load = useCallback(async () => {
    try {
      const r = await getIdeas(h);
      setRows(r.ideas);
      setErr(null);
    } catch (e: any) {
      setErr(e.message);
    }
  }, [h]);

  useEffect(() => {
    setRows(null);
    load();
    const t = setInterval(load, 60_000);
    return () => clearInterval(t);
  }, [load]);

  const shown = (rows || []).filter((r) => f === "all" || r.action.toLowerCase().includes(f));
  return (
    <Panel title="Trade Ideas · Monte Carlo" count={rows?.length} live
      right={
        <div className="flex gap-1">
          {HORIZONS.map((x) => (
            <button key={x} onClick={() => setH(x)}
              className={`text-[9px] px-1.5 rounded ${h === x ? "bg-[#232838] text-fg" : "text-fg-dim"}`}>{x}D</button>
          ))}
        </div>
      }>
      <div className="flex items-center gap-1 px-3 py-1.5 border-b border-[#171a25]">
        {FILTERS.map((x) => (
          <button key={x} onClick={() => setF(x)}
            className={`text-[9px] uppercase px-1.5 rounded ${f === x ? "bg-[#232838] text-fg" : "text-fg-dim"}`}>{x}</button>
        ))}
        <form className="ml-auto flex gap-1" onSubmit={(e) => { e.preventDefault(); if (q.trim()) onOpen(q.trim().toUpperCase(), h); }}>
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Simulate any ticker…"
            className="!py-0.5 !px-1.5 !text-[10px] w-32" />
          <button className="text-[9px] px-1.5 rounded border border-[#2e3140] text-fg-dim hover:text-fg">Run</button>
        </form>
      </div>
      <TrackStrip />
      {err && <div className="p-3 text-[11px] text-accent-red">{err}</div>}
      {!rows && !err && (
        <div className="p-4 text-center text-[11px] text-fg-dim">
          Running 4,000 simulated price paths per stock on live signals… (first run ~30s)
        </div>
      )}
      {rows && (
        <table className="dense w-full text-[11px]">
          <thead className="sticky top-0 bg-[#0d0f16] text-[9px] uppercase tracking-wider text-fg-dim">
            <tr>
              <th className="text-left font-normal px-3 py-1">Call</th>
              <th className="text-left font-normal">Stock</th>
              <th className="text-left font-normal" title="Share of simulated paths that end higher">P(up)</th>
              <th className="text-right font-normal" title="Mean simulated return over the horizon">Exp.</th>
              <th className="text-right font-normal" title="5th-95th percentile of simulated returns">Range 5–95%</th>
              <th className="text-right font-normal pr-3" title="Trade plan: target / stop">Target / Stop</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.ticker} onClick={() => onOpen(r.ticker, h)}
                className="border-t border-[#151823] hover:bg-[#141826] cursor-pointer" title={r.reason}>
                <td className="px-3 py-1.5">
                  <ActionPill a={r.action} edge={r.action === "HOLD" || r.track?.verdict === "reliable"} />
                  <div><TrackBadge t={r.track} /></div>
                </td>
                <td>
                  <div className="font-mono font-semibold">{r.ticker}</div>
                  <div className="text-[9px] text-fg-dim truncate max-w-[130px]">{r.drivers[0] || r.sector}</div>
                </td>
                <td><OddsBar p={r.p_up} /></td>
                <td className="text-right font-mono tabular-nums" style={{ color: r.expected_return_pct >= 0 ? GREEN : RED }}>
                  {pct(r.expected_return_pct)}
                </td>
                <td className="text-right font-mono tabular-nums text-fg-dim whitespace-nowrap">
                  {pct(r.range_pct.p5, 1)} / {pct(r.range_pct.p95, 1)}
                </td>
                <td className="text-right font-mono tabular-nums pr-3 whitespace-nowrap">
                  <span style={{ color: GREEN }}>{r.plan.target}</span>
                  <span className="text-fg-dim"> / </span>
                  <span style={{ color: RED }}>{r.plan.stop}</span>
                </td>
              </tr>
            ))}
            {shown.length === 0 && (
              <tr><td colSpan={6} className="p-4 text-center text-fg-dim">No {f} calls right now</td></tr>
            )}
          </tbody>
        </table>
      )}
      <div className="px-3 py-2 text-[9px] text-fg-dim border-t border-[#171a25]">
        Model output from news signals + each stock&apos;s own 2-year price history. Not investment advice. Size positions so the stop is a loss you can take.
      </div>
    </Panel>
  );
}

function FanChart({ d }: { d: Idea }) {
  const hist = d.history || [];
  const fan = d.fan || [];
  const W = 640, H = 220, pad = 34;
  const all = [...hist, ...fan.flatMap((f) => [f.p5, f.p95]), d.plan.target, d.plan.stop];
  const lo = Math.min(...all), hi = Math.max(...all), span = hi - lo || 1;
  // history gets 70% of the width, the forecast cone 30% (so a 1-5 day cone stays readable)
  const split = pad + 0.7 * (W - pad - 8);
  const x = (i: number) => i <= hist.length - 1
    ? pad + (i / Math.max(hist.length - 1, 1)) * (split - pad)
    : split + ((i - (hist.length - 1)) / Math.max(fan.length, 1)) * (W - 8 - split);
  const y = (v: number) => 8 + (1 - (v - lo) / span) * (H - 28);
  const base = hist.length - 1;
  const band = (a: "p5" | "p25", b: "p95" | "p75") => {
    const up = fan.map((f, i) => `${x(base + 1 + i)},${y(f[b])}`);
    const dn = fan.map((f, i) => `${x(base + 1 + i)},${y(f[a])}`).reverse();
    return `${x(base)},${y(d.price)} ${up.join(" ")} ${dn.join(" ")}`;
  };
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto">
      {[0, 0.25, 0.5, 0.75, 1].map((t) => {
        const v = lo + t * span;
        return (
          <g key={t}>
            <line x1={pad} x2={W - 8} y1={y(v)} y2={y(v)} stroke="#1a1e2b" />
            <text x={2} y={y(v) + 3} fontSize="9" fill="#6b7280">{v.toFixed(v > 1000 ? 0 : 1)}</text>
          </g>
        );
      })}
      {(d.sample_paths || []).map((p, k) => (
        <polyline key={k} fill="none" stroke="#4b5574" strokeOpacity="0.35" strokeWidth="0.7"
          points={[`${x(base)},${y(d.price)}`, ...p.map((v, i) => `${x(base + 1 + i)},${y(v)}`)].join(" ")} />
      ))}
      <polygon points={band("p5", "p95")} fill="#3b82f6" fillOpacity="0.14" />
      <polygon points={band("p25", "p75")} fill="#3b82f6" fillOpacity="0.25" />
      <polyline fill="none" stroke="#93c5fd" strokeWidth="1.5"
        points={[`${x(base)},${y(d.price)}`, ...fan.map((f, i) => `${x(base + 1 + i)},${y(f.p50)}`)].join(" ")} />
      <polyline fill="none" stroke="#e5e7eb" strokeWidth="1.3" points={hist.map((v, i) => `${x(i)},${y(v)}`).join(" ")} />
      <line x1={x(base)} x2={W - 8} y1={y(d.plan.target)} y2={y(d.plan.target)} stroke={GREEN} strokeDasharray="4 3" />
      <line x1={x(base)} x2={W - 8} y1={y(d.plan.stop)} y2={y(d.plan.stop)} stroke={RED} strokeDasharray="4 3" />
      <text x={W - 10} y={y(d.plan.target) - 3} fontSize="9" fill={GREEN} textAnchor="end">target {d.plan.target}</text>
      <text x={W - 10} y={y(d.plan.stop) + 10} fontSize="9" fill={RED} textAnchor="end">stop {d.plan.stop}</text>
      <line x1={x(base)} x2={x(base)} y1={4} y2={H - 18} stroke="#374151" strokeDasharray="2 3" />
      <text x={x(base) - 4} y={H - 6} fontSize="9" fill="#6b7280" textAnchor="end">last 60 days</text>
      <text x={x(base) + 4} y={H - 6} fontSize="9" fill="#6b7280">next {d.horizon_days} trading days</text>
    </svg>
  );
}

function Histogram({ d }: { d: Idea }) {
  const hs = d.histogram || [];
  const max = Math.max(...hs.map((b) => b.n), 1);
  return (
    <div className="flex items-end gap-px h-20">
      {hs.map((b) => (
        <div key={b.x} title={`${b.x.toFixed(1)}%: ${b.n} paths`} className="flex-1"
          style={{ height: `${(b.n / max) * 100}%`, background: b.x >= 0 ? `${GREEN}aa` : `${RED}aa` }} />
      ))}
    </div>
  );
}

export function MonteCarloModal({ ticker, horizon, onClose }: { ticker: string; horizon: number; onClose: () => void }) {
  const [h, setH] = useState(horizon);
  const [d, setD] = useState<Idea | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setD(null);
    setErr(null);
    getMonteCarlo(ticker, h, 5000).then(setD).catch((e) => setErr(e.message));
  }, [ticker, h]);
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);

  const stat = (label: string, value: string, color?: string, title?: string) => (
    <div className="bg-[#10131c] border border-[#1f2230] rounded px-2 py-1.5" title={title}>
      <div className="text-[9px] uppercase tracking-wider text-fg-dim">{label}</div>
      <div className="font-mono text-[13px] tabular-nums" style={{ color }}>{value}</div>
    </div>
  );

  return (
    <div className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-3" onClick={onClose}>
      <div className="w-full max-w-3xl max-h-[92vh] overflow-y-auto bg-[#0b0d14] border border-[#262a38] rounded-lg"
        onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-3 px-4 h-11 border-b border-[#1f2230]">
          <span className="font-mono font-bold">{ticker}</span>
          {d && <span className="text-[11px] text-fg-dim truncate">{d.name} · ₹{d.price}</span>}
          {d && <ActionPill a={d.action} edge={d.action === "HOLD" || d.track?.verdict === "reliable"} />}
          <div className="ml-auto flex gap-1">
            {HORIZONS.map((x) => (
              <button key={x} onClick={() => setH(x)}
                className={`text-[10px] px-2 py-0.5 rounded ${h === x ? "bg-[#232838] text-fg" : "text-fg-dim"}`}>{x}D</button>
            ))}
            <button onClick={onClose} className="ml-2 text-fg-dim hover:text-fg px-1" aria-label="Close">✕</button>
          </div>
        </div>
        {err && <div className="p-4 text-[12px] text-accent-red">{err}</div>}
        {!d && !err && <div className="p-8 text-center text-[12px] text-fg-dim">Simulating 5,000 price paths…</div>}
        {d && (
          <div className="p-4 space-y-3">
            <p className="text-[12px] text-fg-muted">{d.reason}.</p>
            {d.track && (
              <div className="text-[11px] rounded border px-3 py-2"
                style={{ borderColor: d.track.verdict === "reliable" ? `${GREEN}55` : "#2e3140", background: "#10131c" }}>
                {d.track.verdict === "reliable" && <>Track record: in a {d.track.n}-call walk-forward backtest on real NSE prices, <b>{d.track.label}</b> calls were right <b style={{ color: GREEN }}>{Math.round((d.track.hit || 0) * 100)}%</b> of the time, averaging {pct(d.track.avg_pct)} vs the Nifty.</>}
                {d.track.verdict === "paper" && <>Paper-trade only: <b>{d.track.label}</b> calls made money on unseen days ({Math.round((d.track.hit || 0) * 100)}% right, {pct(d.track.avg_pct)} vs the Nifty after costs) but not by a statistically safe margin yet.</>}
                {d.track.verdict === "unproven" && <>Caution: <b>{d.track.label}</b> calls have no proven edge yet. They were right {Math.round((d.track.hit || 0) * 100)}% of the time in the backtest ({d.track.n} calls), about a coin-flip.</>}
                {d.track.verdict === "untested" && <>This horizon hasn&apos;t been backtested yet. Treat it as an estimate only.</>}
              </div>
            )}
            <FanChart d={d} />
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-1.5">
              {stat("Chance of gain", `${Math.round(d.p_up * 100)}%`, d.p_up >= 0.5 ? GREEN : RED, "Calibrated chance of finishing higher (1-day odds matched to the past year's outcomes)")}
              {stat("Expected return", pct(d.expected_return_pct), d.expected_return_pct >= 0 ? GREEN : RED)}
              {stat("Likely range (50%)", `${pct(d.range_pct.p25, 1)} … ${pct(d.range_pct.p75, 1)}`)}
              {stat("Wide range (90%)", `${pct(d.range_pct.p5, 1)} … ${pct(d.range_pct.p95, 1)}`)}
              {stat("Worst 5% (VaR)", `-${d.var95_pct}%`, RED, "In 5% of paths the loss is at least this big")}
              {stat("Avg of worst 5%", d.cvar95_pct != null ? `-${d.cvar95_pct}%` : "–", RED, "Expected shortfall / CVaR")}
              {stat("Daily volatility", `${d.daily_vol_pct}%`)}
              {stat("News tilt", pct(d.event_move_pct), d.event_move_pct >= 0 ? GREEN : RED, "Expected move from live events still to be priced in")}
            </div>
            <div className="bg-[#10131c] border border-[#1f2230] rounded p-3">
              <div className="text-[10px] uppercase tracking-wider text-fg-dim mb-1.5">
                Trade plan ({d.plan.side}) · first level hit wins, else exit at day {d.horizon_days}
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[12px] font-mono">
                <div>Entry <span className="text-fg">₹{d.plan.entry}</span></div>
                <div>Target <span style={{ color: GREEN }}>₹{d.plan.target}</span> <span className="text-fg-dim">({d.plan.side === "long" ? "+" : "-"}{d.plan.target_pct}%)</span></div>
                <div>Stop <span style={{ color: RED }}>₹{d.plan.stop}</span> <span className="text-fg-dim">({d.plan.side === "long" ? "-" : "+"}{d.plan.stop_pct}%)</span></div>
                <div title="Average result of this plan per trade after ~0.14% charges">Expectancy (after costs) <span style={{ color: d.plan.expectancy_pct >= 0 ? GREEN : RED }}>{pct(d.plan.expectancy_pct)}</span></div>
                <div className="text-fg-dim">Reaches target: <span className="text-fg">{Math.round(d.plan.p_target * 100)}%</span></div>
                <div className="text-fg-dim">Stop hit: <span className="text-fg">{Math.round(d.plan.p_stop * 100)}%</span></div>
                <div className="text-fg-dim">Win rate (after costs): <span className="text-fg">{Math.round(d.plan.win_rate * 100)}%</span></div>
                <div className="text-fg-dim">Paths: <span className="text-fg">{d.paths.toLocaleString()}</span></div>
              </div>
            </div>
            <div>
              <div className="text-[10px] uppercase tracking-wider text-fg-dim mb-1">Distribution of {d.horizon_days}-day returns</div>
              <Histogram d={d} />
              <div className="flex justify-between text-[9px] font-mono text-fg-dim mt-0.5">
                <span>{pct(d.histogram?.[0]?.x, 1)}</span><span>0</span><span>{pct(d.histogram?.[d.histogram.length - 1]?.x, 1)}</span>
              </div>
            </div>
            <div className="text-[11px] text-fg-muted space-y-0.5">
              <div className="text-[10px] uppercase tracking-wider text-fg-dim">Why</div>
              {d.drivers.length > 0 && <div>Live drivers: {d.drivers.join(" · ")}</div>}
              {d.why.map((w) => <div key={w}>• {w}</div>)}
              <div>• Volatility from the stock&apos;s own 2-year history (EWMA, updating inside each path); shocks resampled from its real past days, so fat tails are kept.</div>
            </div>
            <p className="text-[10px] text-fg-dim">
              Simulation of what could happen given today&apos;s signals and this stock&apos;s past behaviour. It is not a forecast guarantee or investment advice.
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
