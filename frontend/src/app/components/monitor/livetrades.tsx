"use client";

import { useEffect, useRef, useState } from "react";
import { BookTag } from "./ui";
import { AMBER, GREEN, RED, getFearLedger, getLedger, getRules, notify, pct, type BookCheck, type FearLedger, type Ledger } from "@/lib/signals";

// High-VIX days: FIOS's BUY 5-day calls, paper-recorded only (no orders) until a live record proves them.
function FearPaper() {
  const [f, setF] = useState<FearLedger | null>(null);
  useEffect(() => {
    const load = () => getFearLedger().then(setF).catch(() => {});
    load();
    const t = setInterval(load, 600_000);
    return () => clearInterval(t);
  }, []);
  if (!f || !f.summary.fear_days) return null;
  const s = f.summary;
  const last = f.baskets.find((b) => b.status !== "none");
  return (
    <div className="px-3 pb-1.5 border-t border-[#171a25] pt-1">
      <div className="text-[10px] uppercase tracking-[0.12em] text-fg-muted flex gap-2">
        High-VIX paper test · BUY 5D · no orders
        <span className="ml-auto normal-case tracking-normal font-mono text-[9px] text-fg-dim">
          {s.closed ? <>{s.closed} closed · avg <span style={{ color: (s.avg_net_pct || 0) > 0 ? GREEN : RED }}>{pct(s.avg_net_pct || 0)}</span> · {Math.round((s.win_rate || 0) * 100)}% won{s.as_traded_rs != null && <> · as traded on ₹15k <span style={{ color: s.as_traded_rs >= 0 ? GREEN : RED }}>₹{Math.round(s.as_traded_rs).toLocaleString("en-IN")}</span></>}</> : `${s.baskets} basket${s.baskets === 1 ? "" : "s"}, none closed yet`}
          {" "}(backtest {pct(s.backtest.net_avg_pct)}/basket, not proven)
        </span>
      </div>
      {last && (
        <div className="text-[9px] font-mono text-fg-dim">
          {last.date} → {last.exit_day || "held"} · {last.picks.map((p) => `${p.ticker}${p.net_pct != null ? ` ${pct(p.net_pct)}` : ""}`).join(" · ")}
          {last.net_pct != null && <span style={{ color: last.net_pct >= 0 ? GREEN : RED }}> = {pct(last.net_pct)} ({last.status})</span>}
        </div>
      )}
    </div>
  );
}

const VERDICT: Record<BookCheck["verdict"], string> = { early: "#8b93a7", on_track: GREEN, watch: AMBER, review: RED, stop: RED };

// Live paper results per book against the backtest's own numbers (reports/forward_expect.json).
function PaperCheck({ c }: { c: NonNullable<Ledger["summary"]["check"]> }) {
  return (
    <div className="px-3 pb-1 space-y-0.5">
      {(["rule", "learner"] as const).filter((b) => c[b]).map((b) => {
        const k = c[b]!;
        const e = k.expect || {};
        return (
          <div key={b} className="text-[9px] font-mono">
            <div className="flex gap-2 items-center">
              <BookTag b={b} />
              <span className="text-fg-dim">{k.trades} orders</span>
              {k.avg_pct != null && <span>avg <span style={{ color: k.avg_pct > 0 ? GREEN : RED }}>{pct(k.avg_pct)}</span> (backtest {pct(e.avg_pct || 0)})</span>}
              {k.win != null && <span>right {Math.round(k.win * 100)}% ({Math.round((e.win || 0) * 100)}%)</span>}
              {b === "learner" && k.fill_rate != null && <span>filled {Math.round(k.fill_rate * 100)}% ({Math.round((e.fill_rate || 0) * 100)}%)</span>}
              <span className="ml-auto" style={{ color: k.pnl_rs >= 0 ? GREEN : RED }}>₹{Math.round(k.pnl_rs).toLocaleString("en-IN")}</span>
            </div>
            <div style={{ color: VERDICT[k.verdict] }}>{k.say}{k.trades_to_prove ? ` · proving the edge on live orders alone takes ~${k.trades_to_prove.toLocaleString("en-IN")} orders` : ""}</div>
          </div>
        );
      })}
    </div>
  );
}

export function LiveTrades({ marketOpen }: { marketOpen: boolean }) {
  const [lg, setLg] = useState<Ledger | null>(null);
  const [showDays, setShowDays] = useState(false);
  const [bt, setBt] = useState<{ hit?: number; avg_pct?: number } | null>(null);
  useEffect(() => { getRules().then((r) => setBt(r.calls?.["SELL 1D"]?.test || null)).catch(() => {}); }, []);
  const alerted = useRef<Set<string>>(new Set());
  useEffect(() => {
    const load = () => getLedger().then((l) => {
      setLg(l);
      const today = l.days[0];
      today?.trades.forEach((t) => {
        for (const [flag, label] of [["stop_touched", "STOP hit"], ["target_touched", "TARGET hit"]] as const) {
          const k = `${today.date}|${t.ticker}|${flag}`;
          if (t[flag] && !alerted.current.has(k)) { alerted.current.add(k); notify(`FIOS ${t.ticker}: ${label}`, `${t.action} · P&L ${pct(t.pnl_pct || 0)}`); }
        }
      });
    }).catch(() => {});
    load();
    const t = setInterval(load, marketOpen ? 60_000 : 300_000); // live P&L via /live; ledger itself changes rarely
    return () => clearInterval(t);
  }, [marketOpen]);
  if (!lg) return null;
  const s = lg.summary;
  const today = lg.days[0];
  const isToday = today && today.date === new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  return (
    <div className="border-b border-[#171a25]">
      <div className="px-3 pt-2 pb-1 flex items-center gap-2 text-[10px] uppercase tracking-[0.12em] text-fg-muted">
        {marketOpen && <span className="w-1.5 h-1.5 rounded-full bg-accent-green animate-pulse" />}
        Paper account · every order, placed or not
        <span className="ml-auto normal-case tracking-normal font-mono text-[9px] text-fg-dim">
          {s.trades ? <>{s.days}d · {s.trades} trades · <span style={{ color: (s.hit || 0) >= 0.53 ? GREEN : AMBER }}>{Math.round((s.hit || 0) * 100)}% right</span> · avg <span style={{ color: (s.avg_pct || 0) > 0 ? GREEN : RED }}>{pct(s.avg_pct || 0)}</span> · total {pct(s.sum_pct || 0)}{s.pnl_rs != null && <> · <span style={{ color: s.pnl_rs >= 0 ? GREEN : RED }}>₹{Math.round(s.pnl_rs).toLocaleString("en-IN")}</span></>}</> : "starts with the next session's pre-open plan"}
          {bt && <>{" "}(backtest: {Math.round((bt.hit || 0) * 100)}% · {pct(bt.avg_pct || 0)})</>}
        </span>
      </div>
      <div className="px-3 pb-1 text-[9px] text-fg-dim">FIOS scores every locked order as if you placed it, whether you did or not: sold at the open, a limit only if the open reached it, the stop filled 0.1% worse, bought back at the real 15:15 price, NSE charges taken off.</div>
      {s.check && <PaperCheck c={s.check} />}
      {s.signal && (
        <div className="px-3 pb-1 text-[9px] font-mono">
          <span className="text-fg-dim">FIOS picks, every one sold at the open whatever happened to the order: </span>
          {s.signal.orders} picks · right {Math.round((s.signal.right || 0) * 100)}% · avg <span style={{ color: (s.signal.avg_pct || 0) > 0 ? GREEN : RED }}>{pct(s.signal.avg_pct || 0)}</span>
          {s.signal.kept_out.orders > 0 && <span className="text-fg-dim"> · the Nifty skip and the limits kept {s.signal.kept_out.orders} out: they would have made <span style={{ color: (s.signal.kept_out.avg_pct || 0) > 0 ? GREEN : RED }}>{pct(s.signal.kept_out.avg_pct || 0)}</span> avg, ₹{Math.round(s.signal.kept_out.pnl_rs)} ({(s.signal.kept_out.avg_pct || 0) > 0 ? "the filters cost money so far" : "the filters saved money so far"})</span>}
        </div>
      )}
      {s.kill ? (["rule", "learner"] as const).filter((b) => s.kill?.[b]?.on).map((b) => (
        <div key={b} className="px-3 pb-1 text-[10px]" style={{ color: RED }}>⚠ Kill switch ({b === "rule" ? "old rule" : "self-learning model"}): only {s.kill?.[b]?.wins} of its last 20 trades worked. Its orders are paper only until it recovers.</div>))
        : s.kill_switch && <div className="px-3 pb-1 text-[10px]" style={{ color: RED }}>⚠ Kill switch: fewer than 9 of the last 20 trades worked. Stop trading the rule until it recovers.</div>}
      {isToday && today.trades.length > 0 && (
        <div className="px-3 pb-1">
          <div className="text-[9px] text-fg-dim">Today · plan recorded {today.recorded_at} IST ({today.when === "preopen" ? "before the open" : "late"})</div>
          {today.trades.map((t) => (
            <div key={`${t.ticker}-${t.book || ""}`} className="flex items-center gap-2 text-[10px] font-mono py-0.5">
              <BookTag b={t.book || (t.model === "learner" ? "learner" : undefined)} />
              <span className="w-24 truncate text-fg">{t.ticker}</span>
              {(t.paper || t.placed === false) && <span className="text-[8px]" style={{ color: AMBER }} title={t.why}>NOT PLACED</span>}
              <span className="text-fg-dim">{t.action}</span>
              {t.entry != null ? <>
                <span className="text-fg-dim">{t.entry} → {t.exit}</span>
                <span className="ml-auto" style={{ color: (t.pnl_pct || 0) >= 0 ? GREEN : RED }}>{pct(t.pnl_pct || 0)}{t.pnl_rs != null && ` · ₹${Math.round(t.pnl_rs)}`}</span>
                {t.stop_touched && <span style={{ color: RED }}>STOP</span>}
                {t.target_touched && <span style={{ color: GREEN }}>TARGET</span>}
                <span className="text-[8px] text-fg-dim">{t.status === "closed" && t.exit_how ? ({ "15:15": "out 15:15", "close-est": "out ~15:15", stop: "stopped", now: "live", close: "closed" } as const)[t.exit_how] : t.status}</span>
              </> : t.if_placed ? <>
                <span className="text-fg-dim">{t.if_placed.entry} → {t.if_placed.exit}</span>
                <span className="ml-auto text-fg-dim" title={t.why}>{t.status === "skipped" ? "skipped" : "not filled"} · if placed{" "}
                  <span style={{ color: t.if_placed.pnl_pct >= 0 ? GREEN : RED }}>{pct(t.if_placed.pnl_pct)}{t.if_placed.pnl_rs != null && ` · ₹${Math.round(t.if_placed.pnl_rs)}`}</span>
                  {t.if_placed.status === "live" ? " (live)" : ""}</span>
              </> : <span className="ml-auto text-fg-dim">{t.status === "not_filled" ? (t.why || "limit not reached: no trade") : t.status === "skipped" ? (t.why || "skipped") : t.status === "unscored" ? (t.why || "not scored") : t.limit_price ? `waiting for the open (limit ₹${t.limit_price})` : "waiting for the open"}</span>}
            </div>
          ))}
        </div>
      )}
      {lg.days.length > (isToday ? 1 : 0) && (
        <div className="px-3 pb-1.5">
          <button className="text-[9px] text-fg-dim hover:text-fg" onClick={() => setShowDays(!showDays)}>{showDays ? "▾" : "▸"} past days</button>
          {showDays && lg.days.slice(isToday ? 1 : 0, 30).map((d) => (
            <div key={d.date} className="flex gap-2 text-[9px] font-mono">
              <span className="text-fg-dim w-20">{d.date}</span>
              <span className="truncate flex-1">{d.trades.map((t) => `${t.ticker} ${t.pnl_pct != null ? pct(t.pnl_pct) : t.if_placed ? `(${t.status === "skipped" ? "skipped" : "unfilled"}: ${pct(t.if_placed.pnl_pct)})` : "–"}`).join(" · ") || "no trade"}</span>
              {d.day_pnl_pct != null && <span style={{ color: d.day_pnl_pct >= 0 ? GREEN : RED }}>{pct(d.day_pnl_pct)}</span>}
            </div>
          ))}
        </div>
      )}
      <FearPaper />
    </div>
  );
}
