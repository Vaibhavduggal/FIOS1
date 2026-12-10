"use client";

import { useEffect, useState } from "react";
import { AMBER, GREEN, RED, getPhysical, pct, type Physical } from "@/lib/signals";
import { Panel } from "./ui";

// which market prices each physical reading bears on
const LINKS: Record<string, string[]> = {
  "Strait of Hormuz": ["BRENT", "WTI", "NATGAS"], "Bab el-Mandeb Strait": ["BRENT"], "Suez Canal": ["BRENT"],
  "Malacca Strait": ["BRENT", "COPPER"],
};

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (<>
    <div className="px-3 pt-3 pb-1 text-[10px] uppercase tracking-[0.12em] text-fg-muted">{title}</div>
    {children}
  </>);
}

function Price({ p }: { p?: Physical["prices"][string] }) {
  if (!p || p.price == null) return null;
  const c = (p.change_pct || 0) >= 0 ? GREEN : RED;
  return <span className="font-mono text-[9px] text-fg-dim">{p.label} {p.price.toLocaleString()} <span style={{ color: c }}>{pct(p.change_pct || 0)}</span></span>;
}

export function SatellitePanel() {
  const [d, setD] = useState<Physical | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    const load = () => getPhysical().then((x) => { setD(x); setErr(null); }).catch((e) => setErr(String(e)));
    load(); const t = setInterval(load, 600_000); return () => clearInterval(t);
  }, []);
  const L = d?.layers || {};
  const comm = ["BRENT", "WTI", "NATGAS", "GOLD", "SILVER", "COPPER", "ALUMINIUM", "WHEAT", "SUGAR", "COTTON", "USDINR"];
  return (
    <Panel title="Satellite & physical" right={d && <span className="text-[9px] font-mono text-fg-dim">
      {Object.values(d.status).filter((s) => s.ok).length}/{Object.keys(d.status).length} feeds live</span>}>
      {!d && !err && <div className="p-4 text-[11px] text-fg-dim">Reading satellites… (first load ~10s)</div>}
      {err && <div className="p-4 text-[11px]" style={{ color: RED }}>{err}</div>}
      {d && (
        <div className="flex-1 min-h-0 overflow-y-auto text-[10px]">
          <div className="px-3 py-1.5 border-b border-[#171a25] text-[9px] text-fg-dim">{d.note}</div>

          <Section title={`Alerts feeding the signals (${d.alerts.length})`}>
            {d.alerts.length === 0 && <div className="px-3 pb-1 text-fg-dim">No physical anomaly right now: shipping, refineries, disasters and weather are within normal ranges.</div>}
            {d.alerts.map((a, i) => (
              <div key={i} className="px-3 py-1 border-b border-[#171a25]" style={{ color: AMBER }}>
                {a.title}<span className="text-fg-dim"> → {a.hits.map(([dr, s]) => `${dr} ${s > 0 ? "▲" : "▼"}`).join(", ")}</span>
              </div>))}
          </Section>

          <Section title="Commodity prices (markets)">
            <div className="px-3 pb-1 flex flex-wrap gap-x-3 gap-y-0.5">{comm.map((k) => <Price key={k} p={d.prices[k]} />)}</div>
          </Section>

          <Section title="Chokepoints · tanker transits/day (IMF PortWatch, satellite AIS)">
            {(L.chokepoints || []).map((c) => (
              <div key={c.name} className="px-3 py-1 border-b border-[#171a25]">
                <div className="flex items-center gap-2 font-mono">
                  <span className="text-fg">{c.name}</span>
                  <span className="ml-auto">{c.last7}/day</span>
                  <span className="text-fg-dim">90d norm {c.base90}</span>
                  {c.yoy != null && <span style={{ color: c.yoy < -0.2 ? RED : c.yoy > 0.2 ? GREEN : undefined }}>vs year ago {pct(c.yoy * 100)}</span>}
                </div>
                <div className="flex flex-wrap gap-x-3 text-fg-dim">
                  <span>{c.date}</span>{(LINKS[c.name] || []).map((k) => <Price key={k} p={d.prices[k]} />)}
                </div>
              </div>))}
          </Section>

          <Section title="Refineries & Gulf terminals · heat (NASA FIRMS VIIRS)">
            {(L.thermal || []).map((t) => (
              <div key={t.site} className="px-3 py-0.5 border-b border-[#171a25] flex gap-2 font-mono">
                <span className="text-fg truncate">{t.site}</span>
                <span className="ml-auto" style={{ color: t.spike ? RED : undefined }}>{t.last24h} fires/24h</span>
                <span className="text-fg-dim">norm {t.daily_base}/day</span>
                {t.spike && <span style={{ color: RED }}>SPIKE</span>}
              </div>))}
          </Section>

          <Section title={`Disasters · GDACS orange/red, India & Gulf (${(L.disasters || []).length})`}>
            {(L.disasters || []).length === 0 && <div className="px-3 pb-1 text-fg-dim">None in the last 5 days.</div>}
            {(L.disasters || []).map((x, i) => (
              <div key={i} className="px-3 py-0.5 border-b border-[#171a25] font-mono">
                <span style={{ color: x.level === "Red" ? RED : AMBER }}>{x.level}</span> {x.type} {x.name} · {(x.countries || []).join(", ")}
              </div>))}
          </Section>

          <Section title="Weather · heat & monsoon (Open-Meteo)">
            <div className="px-3 pb-2 flex flex-wrap gap-x-3 font-mono">
              {(L.weather || []).map((w) => <span key={w.type + w.place}>{w.place} {w.type === "heat" ? `${w.tmax_next}°C max` : `${w.rain_7d_mm}mm/7d`}</span>)}
            </div>
          </Section>

          <div className="px-3 pb-3 flex flex-wrap gap-x-3 text-[9px] text-fg-dim">
            {Object.entries(d.status).map(([k, s]) => <span key={k} style={{ color: s.ok ? undefined : RED }}>{k}: {s.detail}</span>)}
          </div>
        </div>
      )}
    </Panel>
  );
}
