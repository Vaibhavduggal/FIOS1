"use client";

import { useEffect, useMemo, useState } from "react";
import { AMBER, GREEN, RED, getRules, type RulesDaily } from "@/lib/signals";

const inr = (x: number) => `₹${Math.round(x).toLocaleString("en-IN")}`;

// small deterministic RNG so the numbers don't jump on every render
function rng(seed: number) { let s = seed >>> 0; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); }

function simulate(daily: number[], edgeScale: number, nDays: number, nSims: number) {
  const mean = daily.reduce((a, b) => a + b, 0) / daily.length;
  const adj = daily.map((x) => x - mean + mean * edgeScale); // keep the day-to-day swings, shrink the edge
  const r = rng(42);
  const totals: number[] = [], dds: number[] = [];
  for (let s = 0; s < nSims; s++) {
    let eq = 0, peak = 0, dd = 0;
    for (let d = 0; d < nDays; d++) {
      eq += adj[Math.floor(r() * adj.length)];
      peak = Math.max(peak, eq); dd = Math.max(dd, peak - eq);
    }
    totals.push(eq); dds.push(dd);
  }
  const q = (a: number[], p: number) => [...a].sort((x, y) => x - y)[Math.floor(p * (a.length - 1))];
  return { p10: q(totals, 0.1), p50: q(totals, 0.5), p90: q(totals, 0.9), dd90: q(dds, 0.9), worstDay: Math.min(...adj) };
}

export function MoneyPlan({ trades }: { trades: { ticker: string; price: number }[] }) {
  const [daily, setDaily] = useState<RulesDaily | null>(null);
  const [tUnseen, setTUnseen] = useState<number | null>(null);
  const [capital, setCapital] = useState(15000);
  const [maxLoss, setMaxLoss] = useState(3000);
  const [conservative, setConservative] = useState(true);
  useEffect(() => {
    try { const c = JSON.parse(localStorage.getItem("fios_money_v2") || "{}"); if (c.capital) setCapital(c.capital); if (c.maxLoss) setMaxLoss(c.maxLoss); } catch {}
    getRules().then((r) => {
      const c = r.calls?.["SELL 1D"];
      setDaily(c?.tradable ? (c.daily || c.rank?.daily || null) : null);
      setTUnseen(c?.test?.t_day ?? null);
    }).catch(() => {});
  }, []);
  useEffect(() => { localStorage.setItem("fios_money_v2", JSON.stringify({ capital, maxLoss })); }, [capital, maxLoss]);

  const plan = useMemo(() => {
    if (!daily) return null;
    const unseen = daily.plain.filter(([d]) => d >= daily.test_from).map(([, x]) => x); // includes no-trade days (0)
    const scale = conservative ? 0.5 : 1;
    const month = simulate(unseen, scale, 21, 3000);
    const year = simulate(unseen, scale, 250, 1500);
    // daily exposure (₹, split across the day's trades) so that a bad year's drawdown (90th pct) fits the max loss
    const byLoss = maxLoss / (year.dd90 / 100);
    const exposure = Math.min(byLoss, capital * 2); // never more than 2x capital (tested: 3x doubled the worst fall for little extra return)
    const k = (x: number) => (x / 100) * exposure;
    const perDay = daily.plain.filter(([d, , n]) => d >= daily.test_from && n > 0).map(([, , n]) => n);
    const avgN = Math.max(1, Math.round(perDay.reduce((a, b) => a + b, 0) / Math.max(perDay.length, 1)));
    return { exposure, perTrade: exposure / avgN, avgN, month, year, k, cappedByCapital: byLoss > capital * 2, n: unseen.length };
  }, [daily, capital, maxLoss, conservative]);

  if (!daily || !plan) return null;
  const { month, year, k } = plan;
  return (
    <div className="px-3 py-2 border-b border-[#171a25] bg-[#0f1220] text-[10px]">
      <div className="flex items-center gap-2 text-[10px] uppercase tracking-[0.12em] text-fg-muted">
        Money plan · SELL intraday, calm markets only (walk-forward record)
        <label className="ml-auto normal-case tracking-normal flex items-center gap-1 text-fg-dim">
          <input type="checkbox" checked={conservative} onChange={(e) => setConservative(e.target.checked)} /> assume half the backtest edge
        </label>
      </div>
      {tUnseen !== null && tUnseen < 2 && (
        <div className="mt-1" style={{ color: AMBER }}>
          Paper-trade first: on unseen days this rule made money but not by a statistically safe margin (t = {tUnseen.toFixed(1)}, need 2).
          A ₹10-20k account loses most of a 0.1-0.2% edge to charges; let the forward test below prove it before risking money.
        </div>
      )}
      <div className="mt-1 flex flex-wrap gap-3 font-mono">
        <label>Capital <input className="w-24 bg-[#171a25] px-1 rounded" type="number" value={capital} onChange={(e) => setCapital(+e.target.value || 0)} /></label>
        <label>Max loss I accept <input className="w-24 bg-[#171a25] px-1 rounded" type="number" value={maxLoss} onChange={(e) => setMaxLoss(+e.target.value || 0)} /></label>
      </div>
      <div className="mt-1.5 grid grid-cols-3 gap-2 font-mono">
        <div><div className="text-[8px] text-fg-dim">PER TRADE</div><span className="text-fg text-[12px]">{inr(plan.perTrade)}</span>
          <div className="text-[8px] text-fg-dim">{inr(plan.exposure)}/day across ~{plan.avgN}{plan.cappedByCapital ? " (capped at 2× capital)" : ""}</div></div>
        <div><div className="text-[8px] text-fg-dim">A MONTH (10 / 50 / 90%)</div>
          <span style={{ color: k(month.p10) < 0 ? RED : GREEN }}>{inr(k(month.p10))}</span> / <span className="text-fg">{inr(k(month.p50))}</span> / <span style={{ color: GREEN }}>{inr(k(month.p90))}</span></div>
        <div><div className="text-[8px] text-fg-dim">RISK</div>
          <span style={{ color: RED }}>bad-year drawdown {inr(k(year.dd90))}</span><div style={{ color: AMBER }}>worst day {inr(k(year.worstDay))}</div></div>
      </div>
      {trades.length > 0 && (
        <div className="mt-1 flex flex-wrap gap-x-3 font-mono">
          <span className="text-fg-dim">today:</span>
          {trades.map((t) => <span key={t.ticker}>{t.ticker} short {Math.max(1, Math.floor(plan.perTrade / t.price)).toLocaleString("en-IN")} sh</span>)}
        </div>
      )}
      <div className="mt-1 text-[9px] text-fg-dim leading-snug">
        From {plan.n} unseen backtest days, resampled. Scale in: weeks 1–2 at 25% of this size; 50% after 10 live days with the
        live record ≥ 50% right and P&L positive; full size after 20 days ≥ 52%. <span style={{ color: RED }}>Stop</span> if the
        live loss reaches half your max loss, or fewer than 9 of the last 20 trades work. Intraday short (MIS) at the open, square off by 15:15.
      </div>
    </div>
  );
}
