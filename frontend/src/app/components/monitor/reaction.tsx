"use client";

import { useEffect, useState } from "react";
import { AMBER, GREEN, RED, getReaction, pct, type Reaction, type ReactionGroup, type ReactionStock } from "@/lib/signals";
import { Panel } from "./ui";

const col = (v: number | null | undefined) => (v == null ? undefined : v > 0 ? GREEN : v < 0 ? RED : undefined);
const p2 = (v: number | null | undefined) => (v == null ? "–" : pct(v));

function Groups({ title, rows }: { title: string; rows: ReactionGroup[] }) {
  if (!rows.length) return null;
  return (
    <div>
      <div className="text-[9px] uppercase tracking-[0.12em] text-fg-dim mb-0.5">{title}</div>
      <table className="dense w-full text-[10px] font-mono">
        <thead><tr className="text-fg-dim text-[8px]"><th className="text-left font-normal">name</th><th className="text-right font-normal">at open</th>
          <th className="text-right font-normal">now</th><th className="text-right font-normal">since open</th><th className="text-right font-normal">biggest</th></tr></thead>
        <tbody>
          {rows.map((g) => (
            <tr key={g.name}>
              <td className="text-fg truncate max-w-[120px]">{g.name} <span className="text-fg-dim">({g.stocks})</span></td>
              <td className="text-right" style={{ color: col(g.gap_pct) }}>{p2(g.gap_pct)}</td>
              <td className="text-right" style={{ color: col(g.now_pct) }}>{p2(g.now_pct)}</td>
              <td className="text-right" style={{ color: col(g.faded_pct) }}>{p2(g.faded_pct)}</td>
              <td className="text-right text-fg-dim">{g.top}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Movers({ title, rows }: { title: string; rows: ReactionStock[] }) {
  return (
    <div className="flex-1 min-w-0">
      <div className="text-[9px] uppercase tracking-[0.12em] text-fg-dim mb-0.5">{title}</div>
      {rows.map((r) => (
        <div key={r.ticker} className="flex gap-1.5 text-[10px] font-mono" title={r.news || ""}>
          <span className="w-20 truncate text-fg">{r.ticker}</span>
          <span className="w-12 text-right" style={{ color: col(r.now_pct) }}>{p2(r.now_pct)}</span>
          <span className="w-14 text-right text-fg-dim">open {p2(r.gap_pct)}</span>
          <span className="flex-1 truncate text-[9px]" style={{ color: r.fios_agrees === true ? GREEN : r.fios_agrees === false ? RED : "#8b93a7" }}>
            {r.fios_read ? `FIOS: ${r.fios_read}${r.fios_agrees === false ? " (wrong way)" : ""}` : "FIOS: no news read"}
          </span>
        </div>
      ))}
    </div>
  );
}

export function ReactionPanel() {
  const [r, setR] = useState<Reaction | null>(null);
  useEffect(() => {
    let stop = false;
    const load = () => getReaction().then((x) => { if (!stop) setR(x); }).catch(() => {});
    load();
    const t = setInterval(load, 60_000);
    return () => { stop = true; clearInterval(t); };
  }, []);
  const b = r?.breadth;
  const gf = r?.gap_fade;
  return (
    <Panel title="Market reaction" count={r?.session} bodyClass="overflow-auto"
      right={b && <span className="text-[9px] font-mono text-fg-dim">{b.up} up · {b.down} down · avg open {p2(b.avg_gap_pct)} → now {p2(b.avg_now_pct)}</span>}>
      <div className="p-3 space-y-3">
        {!r || r.building || !r.stocks ? <div className="text-[10px] text-fg-dim">{r?.note || "loading prices for every FIOS stock…"}</div> : <>
          {r.note && <div className="text-[9px]" style={{ color: AMBER }}>{r.note}</div>}
          <div className="text-[9px] text-fg-dim">How every FIOS stock actually moved today, next to what FIOS read in the news. Shows moves FIOS does not trade, so a big good-news day is visible here even when the Playbook has no order for it.</div>
          <Groups title="Themes (stocks a news driver acts on)" rows={r.themes || []} />
          <div className="flex gap-3">
            <Movers title="Biggest gainers" rows={r.up || []} />
            <Movers title="Biggest losers" rows={r.down || []} />
          </div>
          {gf && (
            <div className="border-t border-[#1f2230] pt-2">
              <div className="flex items-center gap-2 text-[9px] uppercase tracking-[0.12em] text-fg-dim">
                Gap-up fade <span className="normal-case tracking-normal" style={{ color: AMBER }}>{gf.status}</span>
                {gf.avg_pct != null && <span className="ml-auto font-mono normal-case tracking-normal" style={{ color: col(gf.avg_pct) }}>today avg {p2(gf.avg_pct)}</span>}
              </div>
              <div className="text-[9px] text-fg-dim">{gf.rule}. Backtest: {gf.backtest}.</div>
              {gf.stocks.length ? gf.stocks.map((x) => (
                <div key={x.ticker} className="flex gap-2 text-[10px] font-mono">
                  <span className="w-24 truncate text-fg">{x.ticker}</span>
                  <span className="text-fg-dim">opened {p2(x.gap_pct)}, now {p2(x.now_pct)}</span>
                  <span className="ml-auto" style={{ color: col(x.short_from_open_pct) }}>short from open {p2(x.short_from_open_pct)}</span>
                </div>
              )) : <div className="text-[10px] text-fg-dim">no FIOS stock opened 4%+ up today</div>}
            </div>
          )}
          <Groups title="Sectors" rows={r.sectors || []} />
          <div className="text-[8px] text-fg-dim">Prices from Yahoo, refreshed every 2 minutes{r.age_s != null ? ` (this view is ${r.age_s}s old)` : ""}. "At open" = the jump from yesterday's close to today's open, which no order placed at the open can capture.</div>
        </>}
      </div>
    </Panel>
  );
}
