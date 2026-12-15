"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { STATIC, getSnapshot, getLive, getWire, refreshSignals, dirColor, pct, ago, type Live, type Snapshot, type Wire } from "@/lib/signals";
import type { Layers } from "@/app/components/MonitorGlobe";
import { EventDetail, MarketsPanel, NewsFeed, SignalFeed, StockRadar } from "@/app/components/monitor/panels";
import { AnalyzePanel, Simulator } from "@/app/components/monitor/tools";
import { MonteCarloModal, TradeIdeas } from "@/app/components/monitor/ideas";
import { PlaybookPanel } from "@/app/components/monitor/playbook";
import { SatellitePanel } from "@/app/components/monitor/satellite";
import { CommoditiesPanel } from "@/app/components/monitor/commodities";
import { ReactionPanel } from "./components/monitor/reaction";
import { HealthBanner } from "./components/monitor/health";
import { CompaniesPanel } from "@/app/components/monitor/companies";
import { StatusDot } from "@/app/components/monitor/ui";

const MonitorGlobe = dynamic(() => import("@/app/components/MonitorGlobe"), { ssr: false });
const IndiaMap = dynamic(() => import("@/app/components/map/IndiaMap"), { ssr: false });

const POLL_MS = 20000;
const EMPTY: Snapshot = { generated_at: null, status: "connecting", events: [], board: [] };

const SOURCE_LABEL: Record<string, string> = { gdelt: "GDELT", news: "NEWS", x: "X", market: "MKT", ai_briefs: "AI", intel: "INTEL", satellite: "SAT", jev: "JEV" };

export default function MonitorPage() {
  const [snap, setSnap] = useState<Snapshot>(EMPTY);
  const [error, setError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [layers, setLayers] = useState<Layers>({ signals: true, conflicts: true, news: false, arcs: true });
  const [globe, setGlobe] = useState(false);
  const [clock, setClock] = useState("");
  const [newIds, setNewIds] = useState<Set<string>>(new Set());
  const [refreshing, setRefreshing] = useState(false);
  const [tool, setTool] = useState<"playbook" | "reaction" | "ideas" | "gold" | "companies" | "satellite" | "whatif" | "analyze">("playbook");
  const [mc, setMc] = useState<{ t: string; h: number } | null>(null);
  const known = useRef<Set<string>>(new Set());
  const [live, setLive] = useState<Live | null>(null);
  const [alerts, setAlerts] = useState(false);
  useEffect(() => { if (typeof window !== "undefined" && "Notification" in window) setAlerts(Notification.permission === "granted"); }, []);
  const enableAlerts = async () => {
    if (!("Notification" in window)) return;
    const p = await Notification.requestPermission();
    setAlerts(p === "granted");
    if (p === "granted") new Notification("FIOS alerts on", { body: "You'll be told about new trades and stop/target hits while this tab is open." });
  };

  const load = useCallback(async () => {
    try {
      const s = await getSnapshot();
      const ids = new Set(s.events.map((e) => e.id));
      if (known.current.size) {
        const fresh = new Set([...ids].filter((id) => !known.current.has(id)));
        if (fresh.size) {
          setNewIds(fresh);
          setTimeout(() => setNewIds(new Set()), 4000);
        }
      }
      known.current = ids;
      setSnap(s);
      setError(null);
    } catch (e: any) {
      setError(e.message || "API unreachable");
    }
  }, []);

  // fast news wire: publisher feeds re-checked every 15 s; market-moving news triggers an indicator rebuild
  const [wire, setWire] = useState<Wire | null>(null);
  useEffect(() => {
    if (STATIC) return;
    let stop = false, timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const w = await getWire();
        if (!stop) { setWire(w); if (w.pending_rebuild) load(); }
      } catch {}
      if (!stop) timer = setTimeout(tick, 15_000);
    };
    tick();
    return () => { stop = true; clearTimeout(timer); };
  }, [load]);
  const headlines = useMemo(() => {
    const byUrl = new Map<string, NonNullable<Snapshot["headlines"]>[number]>();
    for (const h of [...(wire?.items || []), ...(snap.headlines || [])]) if (!byUrl.has(h.url)) byUrl.set(h.url, h);
    return [...byUrl.values()].sort((a, b) => (b.published || "").localeCompare(a.published || "")).slice(0, 200);
  }, [wire, snap.headlines]);

  // fast price feed: every 10 s while NSE is open, every minute otherwise
  useEffect(() => {
    let stop = false, timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try { const l = await getLive((snap.board || []).slice(0, 20).map((b) => b.ticker)); if (!stop) setLive(l); } catch {}
      if (!stop) timer = setTimeout(tick, live?.market?.open || snap.market?.open ? 10_000 : 60_000);
    };
    tick();
    return () => { stop = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [snap.generated_at]);

  useEffect(() => {
    load();
    const t = setInterval(load, POLL_MS);
    const c = setInterval(() => setClock(new Date().toLocaleTimeString("en-IN", { hour12: false, timeZone: "Asia/Kolkata" })), 1000);
    return () => { clearInterval(t); clearInterval(c); };
  }, [load]);

  const forceRefresh = async () => {
    setRefreshing(true);
    try { await refreshSignals(); await load(); } catch (e: any) { setError(e.message); } finally { setRefreshing(false); }
  };

  const selected = snap.events.find((e) => e.id === selectedId) || null;
  const lp = live?.prices || {};
  const tape = [
    ...(snap.indices || []).map((i) => ({ k: i.name, p: lp[i.symbol]?.price ?? i.price, c: lp[i.symbol]?.change_pct ?? i.change_pct })),
    ...(snap.macro || []).map((m) => ({ k: m.label, p: lp[m.id]?.price ?? m.price, c: lp[m.id]?.change_pct ?? m.change_pct })),
  ].filter((t): t is { k: string; p: number; c: number | undefined } => t.p != null);
  const boardLive = snap.board.map((b) => (lp[b.ticker]?.price != null
    ? { ...b, price: lp[b.ticker].price, change_pct: lp[b.ticker].change_pct ?? b.change_pct } : b));
  const bullish = snap.board.filter((b) => b.bias === "bullish").length;
  const bearish = snap.board.filter((b) => b.bias === "bearish").length;

  return (
    <div className="h-screen flex flex-col bg-[#07080d] text-fg overflow-hidden">
      {/* ── Top bar ── */}
      <header className="h-10 shrink-0 flex items-center gap-4 px-3 border-b border-[#1a1d28] bg-[#0a0c12]">
        <div className="flex items-center gap-2">
          <span className="w-2 h-2 rounded-full bg-accent-red animate-pulse" />
          <span className="font-mono font-bold tracking-[0.2em] text-[12px]">FIOS</span>
          <span className="text-[10px] uppercase tracking-[0.18em] text-fg-dim hidden sm:inline">India Market Monitor</span>
        </div>
        {snap.market && (
          <span title={snap.market.holiday ? `NSE is shut today: ${snap.market.holiday}` : undefined}
            className={`text-[9px] font-mono px-1.5 py-0.5 rounded border ${
            snap.market.open ? "text-accent-green border-accent-green/40" : "text-fg-dim border-[#2e3140]"}`}>
            NSE {snap.market.label}{snap.market.holiday ? ` · ${snap.market.holiday}` : ""}
          </span>
        )}
        <div className="hidden md:flex items-center gap-3 text-[9px] font-mono text-fg-dim">
          {snap.sources && Object.entries(snap.sources).map(([k, v]) => (
            <span key={k} className="flex items-center gap-1" title={`${v.detail}${v.last ? ` · ${ago(v.last)} ago` : ""}${v.every ? ` · every ${v.every}` : ""}`}>
              <StatusDot ok={v.ok} />{SOURCE_LABEL[k] || k}
            </span>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-3 text-[10px] font-mono">
          <span className="text-accent-green">▲{bullish}</span>
          <span className="text-accent-red">▼{bearish}</span>
          <span className="text-fg-dim hidden sm:inline">{snap.events.length} signals</span>
          <span className="text-fg-dim hidden lg:inline" title="Signals rebuild about every minute (GDELT publishes every 15 min); prices refresh every 10 s while NSE is open">
            signals {ago(snap.generated_at)} · prices {live ? ago(live.ts) : "–"}
          </span>
          {live?.market?.open && <span className="text-accent-green flex items-center gap-1"><span className="w-1.5 h-1.5 rounded-full bg-accent-green animate-pulse" />LIVE</span>}
          <button onClick={enableAlerts} className={alerts ? "text-accent-green" : "text-fg-dim hover:text-fg"} title="Browser alerts for new trades and stop/target hits">
            {alerts ? "🔔" : "🔕"}
          </button>
          <button onClick={forceRefresh} disabled={refreshing} className="text-fg-dim hover:text-fg" title="Force a full sweep now">
            {refreshing ? "⟳…" : "⟳"}
          </button>
          <span className="text-fg tabular-nums">{clock} IST</span>
        </div>
      </header>

      {/* ── Ticker tape ── */}
      <div className="h-6 shrink-0 overflow-hidden border-b border-[#1a1d28] bg-[#090b10] relative">
        <div className="absolute whitespace-nowrap flex gap-6 items-center h-full text-[10px] font-mono animate-[tape_60s_linear_infinite]">
          {[...tape, ...tape].map((t, i) => (
            <span key={i}>
              <span className="text-fg-dim">{t.k}</span>{" "}
              <span className="text-fg">{t.p.toLocaleString("en-IN", { maximumFractionDigits: 2 })}</span>{" "}
              <span style={{ color: dirColor(t.c || 0) }}>{pct(t.c)}</span>
            </span>
          ))}
          {tape.length === 0 && <span className="text-fg-dim px-3">Loading market data…</span>}
        </div>
      </div>

      {error && (
        <div className="shrink-0 px-3 py-1 text-[10px] bg-accent-red-bg text-accent-red border-b border-accent-red-border">
          Backend unreachable ({error}). Set NEXT_PUBLIC_API_URL to your FIOS API.
        </div>
      )}

      {/* ── Panel grid ── */}
      <HealthBanner />
      <main className="flex-1 min-h-0 overflow-y-auto lg:overflow-hidden p-1.5 grid gap-1.5 grid-cols-1 lg:grid-cols-12 lg:grid-rows-[minmax(0,58fr)_minmax(0,42fr)]">
        {/* Map */}
        <section className="relative lg:col-span-5 min-h-[360px] bg-[#05060a] border border-[#1f2230] rounded-md overflow-hidden">
          {!globe ? (
            <IndiaMap events={snap.events} conflicts={snap.conflicts || []} headlines={headlines} board={boardLive}
                      selectedId={selectedId} onSelect={setSelectedId} onGlobe={() => setGlobe(true)} />
          ) : (<>
          <MonitorGlobe
              events={snap.events}
              conflicts={snap.conflicts || []}
              headlines={snap.headlines || []}
              layers={layers}
              selectedId={selectedId}
              onSelect={setSelectedId}
            />
            <div className="absolute top-2 left-2 flex flex-col gap-1 bg-[#0b0d14cc] border border-[#1f2230] rounded p-2 backdrop-blur">
              <div className="text-[9px] uppercase tracking-[0.14em] text-fg-dim mb-0.5">Layers</div>
              {([
                ["signals", "Market signals", "#22c55e"],
                ["conflicts", `GDELT conflict (${snap.conflicts?.length || 0})`, "#f97316"],
                ["news", "Geo-tagged news", "#38bdf8"],
                ["arcs", "Impact arcs → India", "#a78bfa"],
              ] as const).map(([k, label, c]) => (
                <label key={k} className="flex items-center gap-1.5 text-[10px] text-fg-muted cursor-pointer select-none">
                  <input type="checkbox" checked={layers[k]} onChange={(e) => setLayers({ ...layers, [k]: e.target.checked })} className="!p-0 w-3 h-3" />
                  <span className="w-2 h-2 rounded-full" style={{ background: c }} />{label}
                </label>
              ))}
            </div>
            <div className="absolute bottom-2 left-2 text-[9px] font-mono text-fg-dim bg-[#0b0d14cc] rounded px-2 py-1">
              <span className="text-accent-green">●</span> bullish for India&nbsp;&nbsp;<span className="text-accent-red">●</span> bearish&nbsp;&nbsp;size = intensity
            </div>
            {snap.counts && (
              <div className="absolute top-2 right-2 text-[9px] font-mono text-fg-dim bg-[#0b0d14cc] rounded px-2 py-1 text-right">
                {snap.counts.items_36h} market-relevant reports (36h)<br />{snap.counts.drivers} drivers monitored
              </div>
            )}
          <button onClick={() => setGlobe(false)} className="absolute bottom-2 right-2 bg-[#0b0d14e6] border border-[#1f2230] rounded px-2 py-0.5 text-[10px] font-mono text-fg-muted hover:text-fg">← India map (2D)</button>
          </>)}
        </section>

        {/* Feed / detail */}
        <div className="lg:col-span-3 min-h-[360px] lg:min-h-0 flex flex-col">
          {selected ? (
            <EventDetail e={selected} onClose={() => setSelectedId(null)} />
          ) : (
            <SignalFeed events={snap.events} selectedId={selectedId} onSelect={setSelectedId} newIds={newIds} />
          )}
        </div>

        <div className="lg:col-span-4 min-h-[360px] lg:min-h-0 flex flex-col">
          <StockRadar rows={boardLive} onPick={setSelectedId} onSimulate={(t) => setMc({ t, h: 5 })} />
        </div>

        {/* Bottom row */}
        <div className="lg:col-span-4 min-h-[300px] lg:min-h-0 flex flex-col">
          <NewsFeed items={headlines} checkedAt={wire?.fetched_at} />
        </div>
        <div className="lg:col-span-3 min-h-[300px] lg:min-h-0 flex flex-col">
          <MarketsPanel indices={snap.indices || []} macro={snap.macro || []} />
        </div>
        <div className="lg:col-span-5 min-h-[420px] lg:min-h-0 flex flex-col gap-1">
          <div className="flex gap-1 shrink-0">
            {(["playbook", "reaction", "gold", "companies", "ideas", "satellite", "whatif", "analyze"] as const).map((t) => (
              <button key={t} onClick={() => setTool(t)}
                className={`text-[10px] uppercase tracking-[0.12em] px-2.5 py-1 rounded border ${tool === t ? "bg-[#1a1e2c] border-[#2e3140] text-fg" : "border-transparent text-fg-dim hover:text-fg"}`}>
                {t === "playbook" ? "Playbook" : t === "reaction" ? "Market reaction" : t === "ideas" ? "All calls" : t === "satellite" ? "Satellite" : t === "gold" ? "Gold & commodities" : t === "companies" ? "Companies" : t === "whatif" ? "What-if" : "Analyze text"}
              </button>
            ))}
          </div>
          <div className="flex-1 min-h-0 flex flex-col">
            {tool === "playbook" && <PlaybookPanel onOpen={(t, h) => setMc({ t, h })} />}
            {tool === "reaction" && <ReactionPanel />}
            {tool === "satellite" && <SatellitePanel />}
            {tool === "gold" && <CommoditiesPanel />}
            {tool === "companies" && <CompaniesPanel />}
            {tool === "ideas" && <TradeIdeas onOpen={(t, h) => setMc({ t, h })} />}
            {tool === "whatif" && <Simulator />}
            {tool === "analyze" && <AnalyzePanel />}
          </div>
        </div>
      </main>
      {mc && <MonteCarloModal ticker={mc.t} horizon={mc.h} onClose={() => setMc(null)} />}
    </div>
  );
}
