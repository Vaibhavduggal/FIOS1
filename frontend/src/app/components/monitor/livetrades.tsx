"use client";

import { useEffect, useRef, useState } from "react";
import { BookTag } from "./ui";
import { AMBER, GREEN, RED, getFearLedger, getLedger, getLive, getRules, notify, pct, type BookCheck, type FearLedger, type Ledger, type LedgerDay, type LedgerTrade, type LivePrice } from "@/lib/signals";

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

const STOP_SLIP = 0.001; // as the ledger: an SL-M stop fills 0.1% beyond its trigger
const rs = (v: number) => `${v >= 0 ? "+" : "−"}₹${Math.abs(Math.round(v)).toLocaleString("en-IN")}`;

function istNow() {
  const t = new Date(new Date().toLocaleString("en-US", { timeZone: "Asia/Kolkata" }));
  return t.getHours() * 60 + t.getMinutes();
}

type Live = { pct: number; rs: number | null; now: number; stop: number | null; away: number | null; stopped: boolean };

// One order's P&L at the latest price: the same fills as the ledger (entry at the open, the SL-M stop filling
// 0.1% beyond its trigger if the day's range reached it, NSE charges off). After 15:15 the ledger's figure is used.
function liveOf(entry: number, side: number, qty: number | null | undefined, costPct: number, stopPct: number | undefined,
  lp: LivePrice | undefined, fallback: { pct?: number; rs?: number | null; now?: number; stopped?: boolean }, frozen: boolean): Live {
  const stop = stopPct ? entry * (1 - side * stopPct / 100) : null;
  if (frozen || !lp?.price) {
    return { pct: fallback.pct ?? 0, rs: fallback.rs ?? null, now: fallback.now ?? entry, stop, stopped: !!fallback.stopped,
      away: stop && fallback.now ? Math.abs(stop / fallback.now - 1) * 100 : null };
  }
  const worst = side < 0 ? lp.day_high : lp.day_low;
  const stopped = !!(stop && worst != null && (side < 0 ? worst >= stop : worst <= stop));
  const exit = stopped && stop ? stop * (1 - side * STOP_SLIP) : lp.price;
  const p = (side * (exit - entry)) / entry * 100 - costPct;
  return { pct: p, rs: qty ? (p / 100) * qty * entry : null, now: lp.price, stop, stopped, away: stop ? Math.abs(stop / lp.price - 1) * 100 : null };
}

// Today's paper trades, live: what FIOS's locked orders are making right now if they were placed.
function TodayLive({ day, marketOpen }: { day: LedgerDay; marketOpen: boolean }) {
  const [px, setPx] = useState<Record<string, LivePrice>>({});
  const [at, setAt] = useState<string>("");
  const frozen = !marketOpen || istNow() >= 15 * 60 + 15;
  const tickers = Array.from(new Set(day.trades.map((t) => t.ticker))).join(",");
  useEffect(() => {
    if (frozen) return;
    const load = () => getLive(tickers.split(",")).then((l) => {
      setPx(l.prices || {});
      setAt(new Date().toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour12: false }));
    }).catch(() => {});
    load();
    const t = setInterval(load, 15_000);
    return () => clearInterval(t);
  }, [tickers, frozen]);

  const cost = (t: LedgerTrade) => t.cost_pct ?? 0.11;
  const rows = day.trades.map((t) => {
    const kept = t.status === "skipped" || t.status === "not_filled";
    const src = kept ? t.if_placed : t.entry != null ? { entry: t.entry, pnl_pct: t.pnl_pct, pnl_rs: t.pnl_rs, exit: t.exit, stopped: t.stopped } : null;
    const lv = src && src.entry != null
      ? liveOf(src.entry, t.side, t.qty, cost(t), t.plan?.stop_pct, px[t.ticker],
        { pct: src.pnl_pct, rs: src.pnl_rs, now: src.exit, stopped: src.stopped }, frozen || t.status === "closed")
      : null;
    return { t, kept, lv, placed: !kept && !!t.qty && t.entry != null };
  });
  const placed = rows.filter((r) => r.placed && r.lv);
  const total = placed.reduce((a, r) => a + (r.lv!.rs || 0), 0);
  const used = placed.reduce((a, r) => a + (r.t.qty || 0) * (r.t.entry || 0), 0);
  const book = (b: string) => {
    const mine = rows.filter((r) => (r.t.book || (r.t.model === "learner" ? "learner" : "rule")) === b);
    const f = mine.filter((r) => r.placed && r.lv);
    return { rs: f.reduce((a, r) => a + (r.lv!.rs || 0), 0), filled: f.length, of: mine.filter((r) => r.t.qty).length };
  };
  const rule = book("rule"), learner = book("learner");
  const kept = rows.filter((r) => r.kept && r.lv && r.t.qty);
  const keptRs = kept.reduce((a, r) => a + (r.lv!.rs || 0), 0);
  const paper = rows.filter((r) => !r.kept && r.t.qty === 0 && r.lv);

  return (
    <div className="mx-3 mb-1.5 mt-0.5 rounded border border-[#1f2433] bg-[#0b0e16] px-2.5 py-1.5">
      <div className="flex items-center gap-2 text-[9px] uppercase tracking-[0.12em] text-fg-muted">
        {!frozen && <span className="w-1.5 h-1.5 rounded-full bg-accent-green animate-pulse" />}
        Today, live · paper
        <span className="ml-auto normal-case tracking-normal font-mono text-fg-dim">
          {frozen ? (marketOpen ? "15:15 exit: final figure after the evening scoring" : "market closed") : `updated ${at || "…"} · every 15 s`}
        </span>
      </div>
      <div className="flex items-baseline gap-2 mt-0.5">
        <span className="text-[22px] font-mono leading-none" style={{ color: total >= 0 ? GREEN : RED }}>{placed.length ? rs(total) : "₹0"}</span>
        <span className="text-[10px] text-fg-dim">
          if you placed FIOS&apos;s orders · {placed.length} order{placed.length === 1 ? "" : "s"}{used ? ` · ₹${Math.round(used).toLocaleString("en-IN")} used` : ""}
          {used ? <> · <span style={{ color: total >= 0 ? GREEN : RED }}>{pct((total / used) * 100)}</span> on it</> : ""}
        </span>
      </div>
      <div className="text-[9px] font-mono text-fg-dim mt-0.5 flex flex-wrap gap-x-3">
        <span><BookTag b="rule" /> <span style={{ color: rule.rs >= 0 ? GREEN : RED }}>{rs(rule.rs)}</span> · {rule.filled} of {rule.of} placed</span>
        <span><BookTag b="learner" /> <span style={{ color: learner.rs >= 0 ? GREEN : RED }}>{rs(learner.rs)}</span> · {learner.filled} of {learner.of} filled</span>
        {kept.length > 0 && <span>kept out by the skip/limits, if placed: <span style={{ color: keptRs >= 0 ? GREEN : RED }}>{rs(keptRs)}</span></span>}
        {paper.length > 0 && <span>too dear to place: {paper.map((r) => `${r.t.ticker} ${pct(r.lv!.pct)}`).join(" · ")}</span>}
      </div>
      <div className="mt-1">
        {rows.map(({ t, kept: k, lv }) => (
          <div key={`${t.ticker}-${t.book || t.model || ""}`} className="flex items-center gap-2 text-[10px] font-mono py-0.5" title={t.why || ""}>
            <BookTag b={t.book || (t.model === "learner" ? "learner" : undefined)} />
            <span className="w-24 truncate text-fg">{t.ticker}</span>
            {(t.paper || t.qty === 0) && !k && <span className="text-[8px]" style={{ color: AMBER }}>NOT PLACED</span>}
            {k && <span className="text-[8px] text-fg-dim">{t.status === "skipped" ? "SKIPPED" : "NOT FILLED"}</span>}
            {lv ? <>
              <span className="text-fg-dim">{(k ? t.if_placed?.entry : t.entry)} → {lv.now.toFixed(lv.now > 1000 ? 0 : 2)}</span>
              {lv.stop && !lv.stopped && <span className="text-[8px] text-fg-dim">stop ₹{lv.stop.toFixed(lv.stop > 1000 ? 0 : 2)} ({lv.away?.toFixed(1)}% away)</span>}
              {lv.stopped && <span className="text-[8px]" style={{ color: RED }}>STOPPED</span>}
              <span className={`ml-auto ${k ? "opacity-60" : ""}`} style={{ color: lv.pct >= 0 ? GREEN : RED }}>
                {k ? "if placed " : ""}{pct(lv.pct)}{lv.rs != null && ` · ${rs(lv.rs)}`}
              </span>
            </> : <span className="ml-auto text-fg-dim">{t.status === "unscored" ? (t.why || "not scored") : t.limit_price ? `waiting for the open (limit ₹${t.limit_price})` : "waiting for the open"}</span>}
          </div>
        ))}
      </div>
      <div className="text-[8px] text-fg-dim mt-0.5">Same fills as the paper account: sold at the open (a limit only if the open reached it), the stop filled 0.1% beyond its trigger if the price got there, bought back at 15:15, NSE charges taken off. FIOS places no orders: this is what its orders are doing.</div>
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
      {isToday && today.trades.length > 0 && <TodayLive day={today} marketOpen={marketOpen} />}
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
