"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { actionColor, getLearning, getPlaybook, notify, GREEN, RED, AMBER, pct, type Learning, type Playbook, type PlaybookCall } from "@/lib/signals";
import { BookTag, Panel } from "./ui";
import { MoneyPlan } from "./moneyplan";
import { LiveTrades } from "./livetrades";

function Pill({ a }: { a: string }) {
  const c = actionColor(a);
  return <span className="text-[9px] font-mono font-bold px-1.5 py-0.5 rounded whitespace-nowrap"
    style={{ color: c, background: `${c}1f`, border: `1px solid ${c}55` }}>{a}</span>;
}

function Record({ r }: { r: PlaybookCall["record"] }) {
  const t = r?.test;
  if (!t || !t.n) return null;
  const good = t.hit >= 0.55 && t.avg_pct > 0;
  return <span className="text-[9px] font-mono" style={{ color: good ? GREEN : AMBER }}
    title={`Walk-forward (each month traded with rules picked on earlier months only): ${t.n} trades, ${Math.round(t.hit * 100)}% made money, avg ${pct(t.avg_pct)} per trade after costs`}>
    tested {Math.round(t.hit * 100)}% · {pct(t.avg_pct)} avg ({t.n})</span>;
}

function TradeCard({ c, onOpen }: { c: PlaybookCall; onOpen: (t: string, h: number) => void }) {
  const long = c.plan.side === "long";
  return (
    <div className="px-3 py-2 border-b border-[#171a25] hover:bg-[#121522] cursor-pointer" onClick={() => onOpen(c.ticker, c.horizon_days)}>
      <div className="flex items-center gap-2">
        <Pill a={c.action} />
        <span className="font-mono font-bold text-fg">{c.ticker}</span>
        <span className="text-[10px] text-fg-dim truncate">{c.name}</span>
        <span className="ml-auto text-[9px] font-mono text-fg-muted">{c.horizon_days === 1 ? "INTRADAY" : `${c.horizon_days}-DAY`}</span>
      </div>
      <div className="mt-1 grid grid-cols-5 gap-2 text-[10px] font-mono">
        <div title={c.limit?.text}><div className="text-fg-dim text-[8px]">ENTRY</div>{c.limit ? (c.limit.any_open ? "at open" : <>open ≥ ₹{c.limit.price}</>) : c.horizon_days === 1 ? "at open" : `~${c.plan.entry}`}</div>
        <div title="The tested rule has no profit target: hold to the exit time (early exits earned less in testing)"><div className="text-fg-dim text-[8px]">EXIT</div>{c.horizon_days === 1 ? "15:15" : `day ${c.horizon_days}`}</div>
        <div><div className="text-fg-dim text-[8px]">STOP</div><span style={{ color: RED }}>{long ? "−" : "+"}{c.plan.stop_pct}%</span></div>
        <div title="Chance the disaster stop is touched during the day (calibrated on the past year)"><div className="text-fg-dim text-[8px]">STOP ODDS</div>{Math.max(1, Math.round((c.plan.p_stop || 0) * 100))}%</div>
        <div title="Calibrated chance the stock closes in the trade's direction"><div className="text-fg-dim text-[8px]">{long ? "ODDS UP" : "ODDS DOWN"}</div>{Math.round((long ? c.p_up : 1 - c.p_up) * 100)}%</div>
      </div>
      {(c.orders && c.orders.length ? c.orders : c.order ? [c.order] : []).map((o, i) => (o.skip
        ? <div key={i} className="mt-1 text-[10px] text-fg-dim"><BookTag b={o.book} /> {o.paper ? "PAPER" : "skip"} ({o.skip})</div>
        : <div key={i} className="mt-1 text-[10px] font-mono">
            <BookTag b={o.book} /> <span className="text-fg">{o.side} {o.qty} sh</span>
            {o.size != null && o.size < 1 && <span title={o.size_why} className="text-fg-dim"> (½ size: downtrend)</span>}
            {o.order_type === "LIMIT" && !o.any_open && <span style={{ color: GREEN }}> LIMIT ₹{o.limit_price}</span>}
            <span className="text-fg-dim"> ≈ ₹{o.value.toLocaleString("en-IN")} · MIS · SL-M </span>
            <span style={{ color: RED }}>₹{o.stop_price}</span>
            <span className="text-fg-dim"> ({o.stop_pct != null && <>= your fill {o.side === "SELL" ? "+" : "−"}{o.stop_pct}% · </>}max loss ₹{o.max_loss_rs})</span>
          </div>))}
      <div className="mt-1 flex flex-wrap gap-x-3 text-[9px] text-fg-dim">
        <Record r={c.record} />
        {c.rank && <span className="font-mono" style={{ color: GREEN }}
          title="Only the top calls of the day by how fast their news is spreading held up in the backtest">
          #{c.rank.position} by {c.rank.by === "learner" ? `the self-learning model (expects ${c.rank.value != null ? (c.rank.value >= 0 ? "+" : "") + c.rank.value.toFixed(2) : "?"}% after costs at an unchanged open)` : "news velocity"}{c.rank.tilt != null ? ` × sector record (${c.rank.tilt > 0 ? "+" : ""}${Math.round(c.rank.tilt * 100)}%)` : ""}</span>}
        <span className="truncate">{c.drivers[0]}</span>
      </div>
      {c.headlines[0] && <div className="mt-0.5 text-[9px] text-fg-muted truncate">“{c.headlines[0]}”</div>}
    </div>
  );
}

export function PlaybookPanel({ onOpen }: { onOpen: (ticker: string, horizon: number) => void }) {
  const [pb, setPb] = useState<Playbook | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const seen = useRef<Set<string> | null>(null);
  const load = useCallback(() => {
    getPlaybook().then((p) => {
      const keys = new Set(p.trades.map((t) => `${t.ticker}|${t.horizon_days}`));
      if (seen.current) p.trades.filter((t) => !seen.current!.has(`${t.ticker}|${t.horizon_days}`))
        .forEach((t) => notify(`FIOS new trade: ${t.action} ${t.ticker}`, `${t.horizon_days === 1 ? "intraday" : t.horizon_days + "-day"} · ${t.drivers[0] || ""}`));
      seen.current = keys;
      setPb(p); setErr(null);
    }).catch((e) => setErr(String(e)));
  }, []);
  useEffect(() => { load(); const t = setInterval(load, 60_000); return () => clearInterval(t); }, [load]);

  const title = pb?.mode === "next_session" ? `Playbook · ${pb.session}` : "Playbook · today";
  return (
    <Panel title={title} right={pb && <span className="text-[9px] font-mono text-fg-dim">{pb.market.ist}</span>}>
      {!pb && !err && <div className="p-4 text-[11px] text-fg-dim">Running simulations…</div>}
      {err && <div className="p-4 text-[11px]" style={{ color: RED }}>{err}</div>}
      {pb && (
        <div className="flex-1 min-h-0 overflow-y-auto">
          <div className="px-3 py-1.5 border-b border-[#171a25] text-[9px] font-mono text-fg-dim flex flex-wrap gap-x-3">
            {pb.mode === "next_session" && <span style={{ color: AMBER }}>Market closed: plan for the next open</span>}
            {pb.context.vix != null && <span>India VIX {pb.context.vix} ({Math.round((pb.context.vix_pct || 0) * 100)}th pct)</span>}
            {pb.context.nifty_tr5 != null && <span>Nifty 5d {pct((pb.context.nifty_tr5 || 0) * 100)}</span>}
            {pb.rules_period && <span>rules tested {pb.rules_period[0]} → {pb.rules_period[1]}</span>}
          </div>
          {pb.decision && <DecisionBanner d={pb.decision} />}
          <LearningBox />
          <LiveTrades marketOpen={!!pb.market?.open} />
          <MoneyPlan trades={pb.trades.filter((t) => t.horizon_days === 1).map((t) => ({ ticker: t.ticker, price: t.price }))} />
          <div className="px-3 pt-2 pb-1 text-[10px] uppercase tracking-[0.12em] text-fg-muted">
            Trades that pass the tested rules ({pb.trades.length})
            {pb.grade === "paper" && <span className="ml-2 normal-case tracking-normal px-1 rounded" style={{ color: AMBER, border: `1px solid ${AMBER}` }}>PAPER TRADE ONLY</span>}
          </div>
          {pb.plan_status?.state === "final" ? (
            <div className="mx-3 mb-1.5 px-2 py-1.5 rounded text-[10px] font-mono" style={{ color: GREEN, border: `1px solid ${GREEN}88` }}>
              <div className="font-sans font-semibold">✅ FINAL LIST for today, locked at {pb.plan_status.locked_at} IST. The orders are in the box at the top.</div>
              <div className="text-fg-muted font-sans">News after the lock does not change today&apos;s trades. The live list below is for information only.</div>
            </div>
          ) : pb.plan_status && pb.trades.length > 0 ? (
            <div className="mx-3 mb-1.5 px-2 py-1 rounded text-[10px]" style={{ color: AMBER, border: `1px solid ${AMBER}66` }}>
              PROVISIONAL: this list follows the news and can change until {pb.plan_status.locks_at} on the trading day. Then it locks; place orders only from the locked list.
            </div>
          ) : null}
          {pb.market_condition && pb.trades.length > 0 && (
            <div className="mx-3 mb-1.5 px-2 py-1 rounded text-[10px]" style={{ color: AMBER, border: `1px solid ${AMBER}66` }}>
              ⏰ 09:07 check (pre-open): {pb.market_condition.text}. Shorts lost money on gap-up days in testing.
            </div>
          )}
          {pb.capital_plan && pb.capital_plan.orders.length > 0 && (
            <div className="px-3 pb-1.5 text-[10px] font-mono text-fg-dim">
              {pb.capital_plan.account && <div>Account <span className="text-fg">₹{Math.round(pb.capital_plan.account.equity).toLocaleString("en-IN")}</span>
                {" "}= start ₹{pb.capital_plan.account.start.toLocaleString("en-IN")} <span style={{ color: pb.capital_plan.account.realised_pnl >= 0 ? GREEN : RED }}>
                {pb.capital_plan.account.realised_pnl >= 0 ? "+" : "−"}₹{Math.abs(Math.round(pb.capital_plan.account.realised_pnl)).toLocaleString("en-IN")}</span> from closed trades (size grows as it earns)</div>}
              ₹{Math.round(pb.capital_plan.capital).toLocaleString("en-IN")} × {pb.capital_plan.leverage} = ₹{(pb.capital_plan.buying_power || 0).toLocaleString("en-IN")} buying power ·
              {" "}{pb.capital_plan.per_trade_by_book
                ? <>half to each book: {Object.entries(pb.capital_plan.per_trade_by_book).map(([b, v]) => `₹${(v || 0).toLocaleString("en-IN")} a ${b === "rule" ? "RULE" : "MODEL"} trade`).join(" · ")}</>
                : <>₹{(pb.capital_plan.per_trade || 0).toLocaleString("en-IN")} a trade</>} · worst case if every stop hits <span style={{ color: RED }}>₹{(pb.capital_plan.worst_case_rs || 0).toLocaleString("en-IN")}</span>
              {pb.capital_plan.account?.month_pct != null && <div>This month {pb.capital_plan.account.month_pct >= 0 ? "+" : ""}{pb.capital_plan.account.month_pct}% (month stop at −6%: paper only until the 1st)</div>}
              {pb.capital_plan.paused && Object.keys(pb.capital_plan.paused).length > 0 && <div className="font-sans" style={{ color: AMBER }}>
                {Array.from(new Set(Object.values(pb.capital_plan.paused))).join(" · ")}</div>}
              {pb.capital_plan.charges_pct != null && <div>Broker + exchange charges ₹{pb.capital_plan.charges_rs} today ({pb.capital_plan.charges_pct}% a trade; the backtest allowed 0.136%)</div>}
              {pb.capital_plan.cost_check && <div className="font-sans" style={{ color: RED }}>{pb.capital_plan.cost_check}</div>}
              <div className="text-fg-muted font-sans">{pb.capital_plan.how}</div>
            </div>
          )}
          {pb.grade && pb.grade !== "proven" && pb.trades.length > 0 && pb.grade_note && (
            <div className="px-3 pb-1.5 text-[10px]" style={{ color: AMBER }}>{pb.grade_note[pb.grade]}</div>
          )}
          {pb.trades.length === 0 && (
            <div className="px-3 pb-2 text-[11px] text-fg-dim">No trade passes the rules right now. That is a valid answer: no edge, no trade.</div>
          )}
          {pb.trades.map((c) => <TradeCard key={`${c.ticker}-${c.horizon_days}`} c={c} onOpen={onOpen} />)}
          <div className="px-3 pt-3 pb-1 text-[10px] uppercase tracking-[0.12em] text-fg-muted">
            Most affected by the news {pb.mode === "next_session" ? "for the next open" : "today"}
          </div>
          {pb.watch.map((w) => (
            <div key={w.ticker} className="px-3 py-1.5 border-b border-[#171a25] text-[10px] hover:bg-[#121522] cursor-pointer"
              onClick={() => onOpen(w.ticker, 1)} title={w.blocked_by.join("\n")}>
              <div className="flex items-center gap-2">
                <span className="font-mono font-bold w-24 truncate" style={{ color: w.net > 0 ? GREEN : RED }}>{w.ticker}</span>
                <span className="font-mono tabular-nums w-12" style={{ color: w.net > 0 ? GREEN : RED }}>{w.net > 0 ? "+" : ""}{w.net.toFixed(2)}</span>
                {w.expected_move_1d_pct != null && <span className="text-fg-dim font-mono" title="Typical 1-day range (25th-75th percentile of simulated paths)">±{(w.expected_move_1d_pct / 2).toFixed(1)}%</span>}
                <span className="ml-auto text-[9px] font-mono" style={{ color: w.tradable ? GREEN : undefined }}>
                  {w.tradable ? "TRADE" : "watch"}</span>
              </div>
              <div className="text-[9px] text-fg-dim truncate">{w.drivers.join(" · ")}</div>
            </div>
          ))}
          <div className="px-3 py-2 text-[9px] text-fg-dim">
            Model output from news + Monte Carlo, checked against a year-long backtest. Not advice; size small and always use the stop.
          </div>
        </div>
      )}
    </Panel>
  );
}


const DECISION_COLOR: Record<string, string> = {
  trade: GREEN, late_ok: GREEN, late_small: AMBER, provisional: AMBER, too_late: RED, no_trade: RED, closed: "#8a90a6",
};

function DecisionBanner({ d }: { d: NonNullable<Playbook["decision"]> }) {
  const c = DECISION_COLOR[d.state] || AMBER;
  const showOrders = d.orders.length > 0 && d.state !== "no_trade";
  return (
    <div className="mx-3 my-2 px-3 py-2 rounded" style={{ border: `2px solid ${c}`, background: `${c}14` }}>
      <div className="text-[14px] font-semibold" style={{ color: c }}>{d.headline}</div>
      <div className="text-[11px] text-fg mt-0.5">{d.detail}</div>
      {d.idle_tip && <div className="text-[10px] text-fg-muted mt-1">{d.idle_tip}</div>}
      {d.rule_skipped && <div className="text-[10px] mt-1" style={{ color: AMBER }}>{d.rule_skipped}</div>}
      {showOrders && (
        <div className={`mt-1.5 text-[11px] font-mono ${d.state === "too_late" || d.state === "closed" ? "opacity-60" : ""}`}>
          {d.orders.map((o) => (
            <div key={`${o.ticker}-${o.book || ""}`}>
              <BookTag b={o.book} /> {o.side} {o.ticker} × {o.qty}{o.size != null && o.size < 1 ? " (½ size: downtrend)" : ""} {o.order_type === "LIMIT" && !o.any_open ? `LIMIT ₹${o.limit_price}` : `@ ~₹${o.price}`} · SL-M stop ₹{o.stop_price}{o.stop_pct != null && ` (fill ${o.side === "SELL" ? "+" : "−"}${o.stop_pct}%)`} · max loss ₹{o.max_loss_rs}{o.charges_rs != null && ` · charges ₹${o.charges_rs}`}
            </div>
          ))}
        </div>
      )}
      {d.final && d.locked_at && <div className="text-[9px] text-fg-dim mt-1">List locked at {d.locked_at} IST. News after that does not change today&apos;s trades.</div>}
    </div>
  );
}


function LearningBox() {
  const [l, setL] = useState<Learning | null>(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const load = () => getLearning().then(setL).catch(() => {});
    load(); const t = setInterval(load, 600_000); return () => clearInterval(t);
  }, []);
  if (!l) return null;
  const r = l.rule;
  const lim = (v: number | null | undefined, f: (x: number) => string) => (v == null ? "off" : f(v));
  return (
    <div className="mx-3 mb-2 px-2 py-1.5 rounded text-[10px] border border-[#23283a]">
      <button className="w-full text-left text-fg-muted" onClick={() => setOpen(!open)}>
        🧠 Learning: {l.live_days} live day{l.live_days === 1 ? "" : "s"} scored + {l.seed_days} backtest days
        {r && <> · {r.month} rule: signal ≥ {r.rule.min_net}, top {Math.min(r.rule.k, 5)}, VIX ≤ {lim(r.rule.vix, (x) => `${Math.round(x * 100)}th pct`)}, Nifty gap ≤ {lim(r.rule.ngap, (x) => `+${(x * 100).toFixed(1)}%`)}</>}
        <span className="float-right">{open ? "▲" : "▼"}</span>
      </button>
      {open && (
        <div className="mt-1 text-fg-dim">
          <div>{l.how} The rule changes at most once a month, never on one day&apos;s result.</div>
          {l.background && (
            <div className="mt-1 p-1.5 rounded border border-[#23283a]">
              <div className="text-fg-muted">
                Background learning: <b style={{ color: l.background.learner_on ? GREEN : undefined }}>
                  {l.background.learner_on ? "the learner ranks trades this month" : "the frozen (tested) ranking is in charge this month"}</b>
              </div>
              <div className="mt-0.5">{l.background.log}</div>
              <div className="mt-1 font-mono flex flex-wrap gap-x-3 gap-y-0.5">
                {l.background.memory.filter((m) => m.n >= 10).map((m) => (
                  <span key={m.sector} title={`${m.n} candidates scored · tilt ${m.tilt > 0 ? "+" : ""}${m.tilt}`}>
                    {m.sector} <span style={{ color: m.avg_pct > 0 ? GREEN : RED }}>{pct(m.avg_pct, 2)}</span>
                  </span>
                ))}
              </div>
              <div className="mt-0.5">After every close each SELL candidate updates its sector&apos;s record. The learner only re-orders the day&apos;s qualifying shorts (news velocity × sector record): it never adds a trade, removes a filter or trades more than 5. A frozen copy runs alongside; the learner trades a month only if it beat the frozen copy over the last 60 scored days, and is switched off if it falls 2.5% behind within a month.</div>
            </div>
          )}
          {l.today && <div className="mt-0.5 text-fg-muted">Today: {l.today.candidates} SELL candidates noted at the lock{l.today.rebuilt ? " (rebuilt as of 08:45)" : ""}, {l.today.post_lock} more from news after the lock. All scored after the close.</div>}
          {r && <div className="mt-0.5">Picked {r.picked_at} on {r.days} days (t {r.past_t}, {r.avg_day_pct != null ? `${r.avg_day_pct > 0 ? "+" : ""}${r.avg_day_pct}%/day` : ""}).</div>}
          {Object.keys(l.groups).length === 0 ? <div className="mt-0.5">No live day scored yet: the first scores land after the close.</div> : (
            <table className="mt-1 font-mono w-full">
              <thead><tr className="text-fg-muted"><td>Candidates (short, after costs)</td><td className="text-right">n</td><td className="text-right">avg</td><td className="text-right">win</td></tr></thead>
              <tbody>
                {Object.entries(l.groups).map(([g, v]) => (
                  <tr key={g}><td className="truncate max-w-[220px]">{g === "traded" ? "rule's top 5 at the lock" : g}</td><td className="text-right">{v.n}</td>
                    <td className="text-right" style={{ color: v.avg_pct > 0 ? GREEN : RED }}>{pct(v.avg_pct)}</td>
                    <td className="text-right">{Math.round(v.win * 100)}%</td></tr>
                ))}
              </tbody>
            </table>
          )}
          {l.latest && l.latest.cands.length > 0 && (
            <div className="mt-2">
              <div className="text-fg-muted">{l.latest.date}, stock by stock (short from the open, after costs; ties in news velocity are ranked arbitrarily):</div>
              <div className="mt-0.5 font-mono flex flex-wrap gap-x-3 gap-y-0.5">
                {[...l.latest.cands].sort((a, b) => (a.group === "traded" ? 0 : 1) - (b.group === "traded" ? 0 : 1) || (b.vel ?? 0) - (a.vel ?? 0)).map((c, i) => (
                  <span key={c.t} title={c.why || "traded"}>
                    <span className={c.group === "traded" ? "text-fg" : "text-fg-dim"}>{c.group === "traded" ? "✓" : `#${(c.why || "").match(/#(\d+)/)?.[1] ?? i + 1}`} {c.t}</span>{" "}
                    <span style={{ color: c.pct > 0 ? GREEN : RED }}>{pct(c.pct, 1)}</span>
                  </span>
                ))}
              </div>
              <div className="mt-0.5">✓ = in the rule's top 5 at the lock (08:45 list, or as rebuilt for 08:45); a list you traded later in the morning can differ. One day proves nothing. Over the backtest year (calm days, per trade after costs) ranks 1-5 made +0.31% (t 4.3), ranks 6-8 +0.17% (t 1.6), rank 9 and below −0.07%.</div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
