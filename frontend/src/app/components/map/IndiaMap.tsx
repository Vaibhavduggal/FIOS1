"use client";

// FIOS India map: a flat, India-centred view of where today's market stories come from and which
// listed companies they reach. Everything is SVG in one Mercator projection (scripts/build_india_geo.py),
// so it needs no tile server and stays crisp at any zoom.

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import GEO from "./geo.json";
import { CITIES, CITY_OF, DELHI_ORIGIN, DRIVER_ORIGIN, PIPELINES, PORTS, SEA_LANES, type LonLat, type Route } from "./places";
import {
  AMBER, GREEN, RED, ago, dirColor, eventBias, pct,
  type BoardRow, type ConflictEvent, type Headline, type SignalEvent,
} from "@/lib/signals";

const W = GEO.w;
const H = GEO.h;
const K = W / (GEO.lon1 - GEO.lon0);
const my = (lat: number) => (180 / Math.PI) * Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360));
const MY_TOP = my(GEO.latTop);
const proj = ([lon, lat]: LonLat): [number, number] => [(lon - GEO.lon0) * K, (MY_TOP - my(Math.max(-80, Math.min(80, lat)))) * K];
const inMap = ([x, y]: [number, number]) => x >= 0 && x <= W && y >= 0 && y <= H;

const INDIA_C = proj([79, 22]);
type Rect = { x0: number; y0: number; x1: number; y1: number };
/** Pull a point outside the visible area onto its edge, along the line from central India
 *  (or from the view's centre when India is out of view), so off-screen stories stay visible. */
function clampEdge(p: [number, number], r: Rect): { p: [number, number]; edge: boolean } {
  if (p[0] >= r.x0 && p[0] <= r.x1 && p[1] >= r.y0 && p[1] <= r.y1) return { p, edge: false };
  const inView = INDIA_C[0] > r.x0 && INDIA_C[0] < r.x1 && INDIA_C[1] > r.y0 && INDIA_C[1] < r.y1;
  const [cx, cy] = inView ? INDIA_C : [(r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2];
  const dx = p[0] - cx, dy = p[1] - cy;
  let t = 1;
  if (dx < 0) t = Math.min(t, (r.x0 - cx) / dx);
  if (dx > 0) t = Math.min(t, (r.x1 - cx) / dx);
  if (dy < 0) t = Math.min(t, (r.y0 - cy) / dy);
  if (dy > 0) t = Math.min(t, (r.y1 - cy) / dy);
  return { p: [cx + dx * t, cy + dy * t], edge: true };
}

function origin(e: SignalEvent, view: Rect): { p: [number, number]; label: string; edge: boolean } {
  const d = DRIVER_ORIGIN[e.driver];
  const firm = e.driver.startsWith("company:") ? CITY_OF[e.driver.slice(8)] : undefined;
  // the geocoder falls back to a country's centre; for India that says nothing about where the story is
  const precise = e.lat != null && e.lng != null && !(e.country === "IN" && Math.abs(e.lat - 22) < 0.01 && Math.abs(e.lng - 79) < 0.01);
  let at: LonLat, label: string;
  if (firm) [at, label] = [CITIES[firm].at, firm];
  else if (d && !(d.useEvent && precise)) [at, label] = [d.at, d.label];
  else if (precise) [at, label] = [[e.lng!, e.lat!], d?.label || e.country || e.label];
  else [at, label] = [DELHI_ORIGIN.at, DELHI_ORIGIN.label];
  const c = clampEdge(proj(at), view);
  return { ...c, label };
}

const line = (pts: LonLat[]) => pts.map((q, i) => `${i ? "L" : "M"}${proj(q).map((v) => v.toFixed(1)).join(",")}`).join("");

const PIPE_COLOR: Record<string, string> = { "OIL PIPELINE": "#a78bfa", "PRODUCT PIPELINE": "#f0abfc", "GAS PIPELINE": "#2dd4bf", "OFFSHORE OIL & GAS": "#a78bfa" };
const LANE_COLOR = "#38bdf8";
const CONFLICT_COLOR: Record<string, string> = { "20": "#dc2626", "19": "#ef4444", "18": "#f97316", "17": "#fb923c", "16": "#a78bfa", "15": "#facc15", "14": "#fbbf24", "13": "#fde047" };
const SEAS: [string, LonLat][] = [["ARABIAN SEA", [64.5, 15]], ["BAY OF BENGAL", [88.5, 15.5]], ["INDIAN OCEAN", [78, 1.5]], ["PERSIAN GULF", [51.5, 27.4]], ["RED SEA", [38.5, 20]]];

type Win = "1h" | "6h" | "24h" | "48h" | "all";
const WIN_H: Record<Win, number> = { "1h": 1, "6h": 6, "24h": 24, "48h": 48, all: 1e6 };
export type MapLayers = { flows: boolean; pipelines: boolean; lanes: boolean; ports: boolean; news: boolean; conflicts: boolean };
const LAYER_LABEL: [keyof MapLayers, string, string][] = [
  ["flows", "News → stock flows", GREEN], ["lanes", "Sea lanes & chokepoints", LANE_COLOR], ["pipelines", "Oil & gas pipelines", "#a78bfa"],
  ["ports", "Ports & refineries", "#e2e8f0"], ["news", "Geo-tagged news", "#38bdf8"], ["conflicts", "GDELT conflict", "#f97316"],
];

interface Props {
  events: SignalEvent[];
  conflicts: ConflictEvent[];
  headlines: Headline[];
  board: BoardRow[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  onGlobe?: () => void;
}

type Flow = { key: string; ev: SignalEvent; city: string; d: string; color: string; width: number; len: number;
  tickers: { t: string; dir: number; score: number }[] };
type View = { x: number; y: number; w: number };
type Tip = { x: number; y: number; body: ReactNode } | null;

export default function IndiaMap({ events, conflicts, headlines, board, selectedId, onSelect, onGlobe }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const svg = useRef<SVGSVGElement>(null);
  const [size, setSize] = useState({ w: 600, h: 420 });
  const [view, setView] = useState<View | null>(null);
  const [win, setWin] = useState<Win>("24h");
  const [layers, setLayers] = useState<MapLayers>({ flows: true, pipelines: true, lanes: true, ports: true, news: true, conflicts: false });
  const [showLayers, setShowLayers] = useState(false);
  const [tip, setTip] = useState<Tip>(null);
  const [now, setNow] = useState(() => Date.now());
  const [hover, setHover] = useState<string | null>(null);
  const drag = useRef<{ x: number; y: number; v: View; moved: boolean } | null>(null);

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 10_000);
    return () => clearInterval(t);
  }, []);

  const home = (w: number, h: number): View => {
    const [x0, y0] = proj([50, 37]);
    const [x1, y1] = proj([101, 4]);
    const vw = Math.max(x1 - x0, ((y1 - y0) * w) / h);
    const vh = (vw * h) / w;
    return { x: (x0 + x1) / 2 - vw / 2, y: (y0 + y1) / 2 - vh / 2, w: vw };
  };

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver((e) => {
      const { width, height } = e[0].contentRect;
      if (width < 10 || height < 10) return;
      setSize({ w: width, h: height });
      setView((v) => v || home(width, height));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const v = view || home(size.w, size.h);
  const vh = (v.w * size.h) / size.w;
  const s = v.w / size.w; // map units per screen pixel

  // wheel zoom around the cursor (native listener: React's wheel handler is passive)
  useEffect(() => {
    const el = svg.current;
    if (!el) return;
    const onWheel = (ev: WheelEvent) => {
      ev.preventDefault();
      const r = el.getBoundingClientRect();
      zoomAt(Math.exp(ev.deltaY * 0.0015), (ev.clientX - r.left) / r.width, (ev.clientY - r.top) / r.height);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  });

  const zoomAt = (f: number, fx = 0.5, fy = 0.5) =>
    setView((cur) => {
      const c = cur || home(size.w, size.h);
      const w = Math.max(55, Math.min(W * 1.4, c.w * f));
      const ch = (c.w * size.h) / size.w, nh = (w * size.h) / size.w;
      return { x: c.x + fx * (c.w - w), y: c.y + fy * (ch - nh), w };
    });

  const cutoff = now - WIN_H[win] * 3600e3;
  const ts = (iso?: string | null) => (iso ? Date.parse(iso) || 0 : 0);

  const live = useMemo(() => {
    const m: Record<string, BoardRow> = {};
    for (const b of board) m[b.ticker] = b;
    return m;
  }, [board]);

  const evs = useMemo(
    () => events.filter((e) => ts(e.last_seen || e.first_seen) >= cutoff && e.signals.length)
      .sort((a, b) => b.intensity - a.intensity).slice(0, 10),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [events, cutoff],
  );

  const activeDrivers = useMemo(() => {
    const m: Record<string, SignalEvent> = {};
    for (const e of evs) if (!m[e.driver] || m[e.driver].intensity < e.intensity) m[e.driver] = e;
    return m;
  }, [evs]);
  const routeEvent = (r: { drivers: string[] }) =>
    r.drivers.map((d) => activeDrivers[d]).filter(Boolean).sort((a, b) => b.intensity - a.intensity)[0] as SignalEvent | undefined;

  const { flows, origins, cities } = useMemo(() => {
    const flows: Flow[] = [];
    const origins: { ev: SignalEvent; p: [number, number]; label: string; edge: boolean }[] = [];
    const cities: Record<string, { t: string; dir: number; score: number; ev: SignalEvent }[]> = {};
    const m = 22 * s;
    const rect = { x0: v.x + m, x1: v.x + v.w - m, y0: v.y + m * 1.6, y1: v.y + vh - m * 2.2 };
    evs.forEach((ev, i) => {
      const o = origin(ev, rect);
      origins.push({ ev, ...o });
      const groups: Record<string, { t: string; dir: number; score: number }[]> = {};
      const drawn = i < 6 || ev.id === selectedId;
      for (const sg of [...ev.signals].sort((a, b) => b.score - a.score).slice(0, 14)) {
        const city = CITY_OF[sg.ticker];
        if (!city) continue;
        (groups[city] ||= []).push({ t: sg.ticker, dir: sg.direction, score: sg.score });
        (cities[city] ||= []).push({ t: sg.ticker, dir: sg.direction, score: sg.score, ev });
      }
      if (!drawn) return;
      Object.entries(groups).sort((a, b) => Math.max(...b[1].map((q) => q.score)) - Math.max(...a[1].map((q) => q.score)))
        .slice(0, ev.id === selectedId ? 8 : 3).forEach(([city, ts], j) => {
        const [px, py] = proj(CITIES[city].at);
        const [ox, oy] = o.p;
        const dx = px - ox, dy = py - oy, len = Math.hypot(dx, dy);
        if (len < 6) return;
        const bend = (((i + j) % 2 ? 1 : -1) * 0.18 + (j % 3) * 0.04) * len;
        const cx = (ox + px) / 2 - (dy / len) * bend, cy = (oy + py) / 2 + (dx / len) * bend;
        const net = ts.reduce((a, q) => a + q.dir * q.score, 0);
        const top = Math.max(...ts.map((q) => q.score));
        flows.push({ key: `${ev.id}-${city}`, ev, city, tickers: ts, len, color: dirColor(net),
          width: 1 + Math.min(3, top * 3), d: `M${ox.toFixed(1)},${oy.toFixed(1)}Q${cx.toFixed(1)},${cy.toFixed(1)} ${px.toFixed(1)},${py.toFixed(1)}` });
      });
    });
    return { flows, origins, cities };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [evs, selectedId, v.x, v.y, v.w, vh]);

  const news = useMemo(
    () => headlines.filter((h) => h.lat != null && h.lng != null && ts(h.published) >= cutoff)
      .map((h) => ({ h, p: proj([h.lng!, h.lat!]), age: (now - ts(h.published)) / 60000 }))
      .filter((n) => inMap(n.p)).slice(0, 120),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [headlines, cutoff, now],
  );
  const latest = useMemo(
    () => [...headlines].filter((h) => h.drivers?.length).sort((a, b) => ts(b.published) - ts(a.published))[0],
    [headlines],
  );
  const conf = useMemo(
    () => (layers.conflicts ? conflicts.map((c) => ({ c, p: proj([c.lng, c.lat]) })).filter((q) => inMap(q.p)).slice(0, 200) : []),
    [conflicts, layers.conflicts],
  );

  const focus = hover || selectedId;
  const dim = (id: string) => (focus && focus !== id ? 0.15 : 1);
  const showTip = (e: React.MouseEvent, body: ReactNode) => {
    const r = box.current!.getBoundingClientRect();
    setTip({ x: e.clientX - r.left, y: e.clientY - r.top, body });
  };
  const tick = (t: string, dir: number) => {
    const b = live[t];
    return (
      <span key={t} className="mr-2 font-mono whitespace-nowrap">
        <span style={{ color: dirColor(dir) }}>{dir > 0 ? "▲" : "▼"}{t}</span>
        {b?.change_pct != null && <span style={{ color: dirColor(b.change_pct) }}> {pct(b.change_pct, 1)}</span>}
      </span>
    );
  };
  const routeTip = (r: Route, ev?: SignalEvent) => (
    <>
      <div className="font-semibold text-fg">{r.name}</div>
      <div className="text-[9px] tracking-wider mt-0.5" style={{ color: ev ? dirColor(eventBias(ev)) : "#8a8f9c" }}>
        {r.kind} · {ev ? "LIVE STORY ON THIS ROUTE" : "NO LIVE STORY"}
      </div>
      {ev && <div className="mt-1 text-fg-muted">{ev.label}: {ev.title}</div>}
      <div className="mt-1 text-[9px] text-fg-dim">Approximate route. FIOS does not measure flow on it.</div>
    </>
  );

  const fs = (px: number) => px * s;
  const anim = (dashPx: number, gapPx: number, secs: number, reverse = false) => ({
    strokeDasharray: `${fs(dashPx)} ${fs(gapPx)}`,
    animation: `fios-dash ${secs}s linear infinite${reverse ? " reverse" : ""}`,
    ["--dash" as string]: `${-fs(dashPx + gapPx)}px`,
  });

  return (
    <div ref={box} className="absolute inset-0 select-none" style={{ background: "#04060b" }} onMouseLeave={() => setTip(null)}>
      <svg
        ref={svg}
        width={size.w}
        height={size.h}
        viewBox={`${v.x} ${v.y} ${v.w} ${vh}`}
        className="block touch-none"
        style={{ cursor: drag.current ? "grabbing" : "grab" }}
        onPointerDown={(e) => {
          (e.target as Element).setPointerCapture?.(e.pointerId);
          drag.current = { x: e.clientX, y: e.clientY, v, moved: false };
        }}
        onPointerMove={(e) => {
          const d = drag.current;
          if (!d) return;
          const dx = e.clientX - d.x, dy = e.clientY - d.y;
          if (Math.abs(dx) + Math.abs(dy) > 3) d.moved = true;
          if (d.moved) { setTip(null); setView({ ...d.v, x: d.v.x - dx * s, y: d.v.y - dy * s }); }
        }}
        onPointerUp={() => { setTimeout(() => (drag.current = null), 0); }}
      >
        <defs>
          <radialGradient id="fios-sea" cx="50%" cy="55%" r="70%">
            <stop offset="0%" stopColor="#0a1322" />
            <stop offset="100%" stopColor="#04060b" />
          </radialGradient>
          <filter id="fios-glow" x="-50%" y="-50%" width="200%" height="200%">
            <feGaussianBlur stdDeviation={fs(2.2)} result="b" />
            <feMerge><feMergeNode in="b" /><feMergeNode in="SourceGraphic" /></feMerge>
          </filter>
        </defs>
        <rect x={-W} y={-H} width={W * 3} height={H * 3} fill="url(#fios-sea)" />

        {/* graticule */}
        <g stroke="#0f1a2b" strokeWidth={fs(0.6)}>
          {Array.from({ length: 17 }, (_, i) => 30 + i * 5).map((lon) => { const x = proj([lon, 0])[0]; return <line key={lon} x1={x} x2={x} y1={0} y2={H} />; })}
          {Array.from({ length: 12 }, (_, i) => -10 + i * 5).map((lat) => { const y = proj([60, lat])[1]; return <line key={lat} x1={0} x2={W} y1={y} y2={y} />; })}
        </g>

        {/* land */}
        <g fill="#0d121c" stroke="#1c2536" strokeWidth={fs(0.6)}>
          {GEO.land.map((c) => <path key={c.name} d={c.d} />)}
        </g>
        <path d={GEO.india} fill="#122033" stroke="#3b82f6" strokeOpacity={0.75} strokeWidth={fs(1.1)} filter="url(#fios-glow)" />
        <g fontSize={fs(9)} fill="#334155" textAnchor="middle" style={{ letterSpacing: fs(1.5) }} pointerEvents="none">
          {GEO.land.filter((c) => c.area > 25).map((c) => <text key={c.name} x={c.x} y={c.y}>{c.name.toUpperCase()}</text>)}
          {SEAS.map(([n, at]) => { const [x, y] = proj(at); return <text key={n} x={x} y={y} fill="#1e3a5f" fontStyle="italic">{n}</text>; })}
        </g>
        <text x={proj([79.5, 22.5])[0]} y={proj([79.5, 22.5])[1]} fontSize={fs(15)} fill="#3b82f6" fillOpacity={0.35} textAnchor="middle" style={{ letterSpacing: fs(6) }} pointerEvents="none">INDIA</text>

        {/* sea lanes */}
        {layers.lanes && SEA_LANES.map((r) => {
          const ev = routeEvent(r);
          const c = ev ? dirColor(eventBias(ev)) : LANE_COLOR;
          const d = line(r.pts);
          return (
            <g key={r.id} onMouseMove={(e) => showTip(e, routeTip(r, ev))} onMouseLeave={() => setTip(null)}
               onClick={() => ev && onSelect(ev.id)} style={{ cursor: ev ? "pointer" : "default" }}>
              <path d={d} fill="none" stroke="transparent" strokeWidth={fs(10)} />
              <path d={d} fill="none" stroke={c} strokeOpacity={ev ? 0.35 : 0.18} strokeWidth={fs(ev ? 3 : 1.6)} strokeLinejoin="round" />
              <path d={d} fill="none" stroke={c} strokeOpacity={ev ? 0.95 : 0.55} strokeWidth={fs(ev ? 1.8 : 1)} strokeLinecap="round"
                    style={anim(ev ? 7 : 4, ev ? 9 : 10, ev ? 0.9 : 2.6)} />
            </g>
          );
        })}

        {/* pipelines */}
        {layers.pipelines && PIPELINES.map((r) => {
          const ev = routeEvent(r);
          const base = PIPE_COLOR[r.kind] || "#a78bfa";
          const d = line(r.pts);
          return (
            <g key={r.id} onMouseMove={(e) => showTip(e, routeTip(r, ev))} onMouseLeave={() => setTip(null)}
               onClick={() => ev && onSelect(ev.id)} style={{ cursor: ev ? "pointer" : "default" }}>
              <path d={d} fill="none" stroke="transparent" strokeWidth={fs(9)} />
              <path d={d} fill="none" stroke={base} strokeOpacity={0.55} strokeWidth={fs(ev ? 2.6 : 1.8)} strokeLinejoin="round" />
              <path d={d} fill="none" stroke={ev ? dirColor(eventBias(ev)) : "#f8fafc"} strokeOpacity={ev ? 1 : 0.55}
                    strokeWidth={fs(ev ? 1.6 : 0.9)} strokeLinecap="round" style={anim(2, ev ? 6 : 12, ev ? 0.8 : 2.2)} />
            </g>
          );
        })}

        {/* ports, refineries, chokepoints */}
        {layers.ports && PORTS.map((p) => {
          const [x, y] = proj(p.at);
          const ev = routeEvent(p);
          const c = ev ? dirColor(eventBias(ev)) : p.kind === "refinery" ? "#f0abfc" : p.kind === "chokepoint" ? "#fbbf24" : "#cbd5e1";
          const r = fs(p.kind === "chokepoint" ? 4 : 2.6);
          return (
            <g key={p.name} onMouseMove={(e) => showTip(e, (
                 <>
                   <div className="font-semibold text-fg">{p.name}</div>
                   <div className="text-[9px] tracking-wider uppercase" style={{ color: c }}>{p.kind}{ev ? " · live story" : ""}</div>
                   {ev && <div className="mt-1 text-fg-muted">{ev.label}: {ev.title}</div>}
                 </>))}
               onMouseLeave={() => setTip(null)} onClick={() => ev && onSelect(ev.id)}>
              {p.kind === "chokepoint" ? (
                <>
                  {ev && <circle cx={x} cy={y} r={r} fill="none" stroke={c} strokeWidth={fs(1.2)} className="fios-ping" />}
                  <circle cx={x} cy={y} r={r} fill="#04060b" stroke={c} strokeWidth={fs(1.4)} />
                  <circle cx={x} cy={y} r={r * 0.35} fill={c} />
                  <text x={x + r * 1.6} y={y - r * 1.2} fontSize={fs(9)} fill={c} fillOpacity={0.9}>{p.name}</text>
                </>
              ) : p.kind === "refinery" ? (
                <rect x={x - r * 0.8} y={y - r * 0.8} width={r * 1.6} height={r * 1.6} transform={`rotate(45 ${x} ${y})`} fill={c} fillOpacity={0.85} />
              ) : (
                <rect x={x - r * 0.8} y={y - r * 0.8} width={r * 1.6} height={r * 1.6} fill="#04060b" stroke={c} strokeWidth={fs(1)} />
              )}
              {p.kind !== "chokepoint" && s < 0.55 && <text x={x + r * 1.5} y={y + r * 0.6} fontSize={fs(8)} fill="#64748b">{p.name}</text>}
            </g>
          );
        })}

        {/* GDELT conflict */}
        {conf.map(({ c, p }) => (
          <circle key={c.id} cx={p[0]} cy={p[1]} r={fs(1.6 + Math.min(3, Math.log10(c.mentions + 1)))} fill={CONFLICT_COLOR[c.root] || AMBER} fillOpacity={0.55}
                  onMouseMove={(e) => showTip(e, (<><div className="text-[9px] uppercase" style={{ color: CONFLICT_COLOR[c.root] || AMBER }}>GDELT · {c.type}</div>
                    <div className="font-semibold text-fg">{c.headline || [c.actor1, c.actor2].filter(Boolean).join(" → ")}</div>
                    <div className="text-fg-dim">{c.place} · {c.mentions} mentions</div></>))}
                  onMouseLeave={() => setTip(null)} onClick={() => c.url && window.open(c.url, "_blank", "noopener")} style={{ cursor: "pointer" }} />
        ))}

        {/* news blips */}
        {layers.news && news.map(({ h, p, age }, i) => (
          <g key={h.url + i} onMouseMove={(e) => showTip(e, (<><div className="text-[9px] uppercase text-[#38bdf8]">{h.publisher || h.source} · {ago(h.published)}</div>
               <div className="font-semibold text-fg">{h.title}</div></>))}
             onMouseLeave={() => setTip(null)} onClick={() => window.open(h.url, "_blank", "noopener")} style={{ cursor: "pointer" }}>
            {age < 20 && <circle cx={p[0]} cy={p[1]} r={fs(3)} fill="none" stroke="#38bdf8" strokeWidth={fs(1)} className="fios-ping" />}
            <circle cx={p[0] + ((i * 7) % 5 - 2) * fs(1.5)} cy={p[1] + ((i * 3) % 5 - 2) * fs(1.5)} r={fs(age < 60 ? 2.4 : 1.7)}
                    fill="#38bdf8" fillOpacity={Math.max(0.25, 1 - age / 600)} />
          </g>
        ))}

        {/* news → stock flows */}
        {layers.flows && flows.map((f) => {
          const op = dim(f.ev.id);
          const px = f.len / s;
          return (
            <g key={f.key} opacity={op} style={{ cursor: "pointer" }} onMouseEnter={() => setHover(f.ev.id)} onClick={() => !drag.current?.moved && onSelect(f.ev.id)}
               onMouseMove={(e) => showTip(e, (
                 <>
                   <div className="text-[9px] uppercase tracking-wider" style={{ color: f.color }}>{f.ev.label} → {f.city}</div>
                   <div className="font-semibold text-fg my-0.5">{f.ev.title}</div>
                   <div>{f.tickers.map((q) => tick(q.t, q.dir))}</div>
                   <div className="text-fg-dim mt-0.5">intensity {Math.round(f.ev.intensity * 100)} · {f.ev.sources} sources · last report {ago(f.ev.last_seen)} ago</div>
                 </>))}
               onMouseLeave={() => { setTip(null); setHover(null); }}>
              <path d={f.d} fill="none" stroke="transparent" strokeWidth={fs(9)} />
              <path d={f.d} fill="none" stroke={f.color} strokeOpacity={focus === f.ev.id ? 0.3 : 0.12} strokeWidth={fs(f.width + 2.5)} />
              <path d={f.d} fill="none" stroke={f.color} strokeOpacity={focus === f.ev.id ? 1 : 0.55} strokeWidth={fs(focus === f.ev.id ? f.width : 1)}
                    strokeLinecap="round" style={focus === f.ev.id ? anim(6, 7, 0.6) : undefined} />
              <circle r={fs(2.2)} fill={f.color} stroke="#fff" strokeWidth={fs(0.8)}>
                <animateMotion dur={`${Math.max(1.2, px / 140).toFixed(2)}s`} repeatCount="indefinite" path={f.d} />
              </circle>
            </g>
          );
        })}

        {/* story origins */}
        {layers.flows && origins.map((o, oi) => {
          const c = dirColor(eventBias(o.ev));
          const r = fs(4 + o.ev.intensity * 6);
          const [x, y] = o.p;
          return (
            <g key={o.ev.id} opacity={dim(o.ev.id)} style={{ cursor: "pointer" }} onMouseEnter={() => setHover(o.ev.id)} onClick={() => onSelect(o.ev.id)}
               onMouseMove={(e) => showTip(e, (
                 <>
                   <div className="text-[9px] uppercase tracking-wider" style={{ color: c }}>{o.ev.label} · {o.label}</div>
                   <div className="font-semibold text-fg my-0.5">{o.ev.title}</div>
                   <div>{o.ev.signals.slice(0, 8).map((q) => tick(q.ticker, q.direction))}</div>
                   <div className="text-fg-dim mt-0.5">confidence {Math.round(o.ev.confidence * 100)}% · {o.ev.n_items} reports · newest {ago(o.ev.last_seen)} ago</div>
                 </>))}
               onMouseLeave={() => { setTip(null); setHover(null); }}>
              <circle cx={x} cy={y} r={r} fill="none" stroke={c} strokeWidth={fs(1.5)} className="fios-ping" />
              <circle cx={x} cy={y} r={r * 0.55} fill={c} fillOpacity={0.9} stroke="#04060b" strokeWidth={fs(1)} />
              {(oi < 5 || focus === o.ev.id) && <text x={x < v.x + v.w * 0.22 ? x - r : x > v.x + v.w * 0.78 ? x + r : x} y={y - r - fs(4)} fontSize={fs(9)} fill={c} textAnchor={x < v.x + v.w * 0.22 ? "start" : x > v.x + v.w * 0.78 ? "end" : "middle"} fontWeight={600}
                    stroke="#04060b" strokeWidth={fs(3)} paintOrder="stroke">{o.edge ? `${o.label} ↗` : o.ev.label.split(":")[0]}</text>}
            </g>
          );
        })}

        {/* cities, with the stocks the live stories reach */}
        {Object.entries(CITIES).map(([name, c]) => {
          const [x, y] = proj(c.at);
          const hits = cities[name] || [];
          const uniq = Object.values(hits.reduce<Record<string, { t: string; dir: number; score: number }>>((m, q) => {
            const cur = m[q.t];
            if (!cur) m[q.t] = { t: q.t, dir: q.dir * q.score, score: q.score };
            else { cur.dir += q.dir * q.score; cur.score = Math.max(cur.score, q.score); }
            return m;
          }, {})).sort((a, b) => b.score - a.score);
          if (!uniq.length && !c.major && s > 0.5) return null;
          const net = uniq.reduce((a, q) => a + q.dir, 0);
          const col = uniq.length ? dirColor(net) : "#64748b";
          const r = fs(uniq.length ? 3 + Math.min(5, uniq.length) : 2);
          const up = uniq.filter((q) => q.dir > 0).length, dn = uniq.length - up;
          const label = uniq.length === 1 ? `${name} ${uniq[0].dir > 0 ? "▲" : "▼"}${uniq[0].t}`
            : uniq.length ? `${name} ${up ? `▲${up}` : ""}${up && dn ? " " : ""}${dn ? `▼${dn}` : ""}` : name;
          const best = hits.sort((a, b) => b.score - a.score)[0];
          return (
            <g key={name} style={{ cursor: uniq.length ? "pointer" : "default" }} onClick={() => best && onSelect(best.ev.id)}
               onMouseMove={(e) => uniq.length && showTip(e, (
                 <>
                   <div className="text-[9px] uppercase tracking-wider text-fg-dim">{name} · head offices of affected stocks</div>
                   <div className="mt-1">{uniq.map((q) => tick(q.t, q.dir))}</div>
                   <div className="text-fg-dim mt-1">{[...new Set(hits.map((h) => h.ev.label))].join(" · ")}</div>
                 </>))}
               onMouseLeave={() => setTip(null)}>
              {uniq.length > 0 && <circle cx={x} cy={y} r={r} fill="none" stroke={col} strokeWidth={fs(1.2)} className="fios-ping" />}
              <circle cx={x} cy={y} r={r * (uniq.length ? 0.6 : 1)} fill={uniq.length ? col : "#94a3b8"} stroke="#04060b" strokeWidth={fs(1)} />
              <text x={c.lab === "l" ? x - r - fs(3) : c.lab === "b" ? x : x + r + fs(3)} y={c.lab === "b" ? y + r + fs(10) : y + fs(3)}
                    textAnchor={c.lab === "l" ? "end" : c.lab === "b" ? "middle" : "start"} fontSize={fs(uniq.length ? 10 : 8.5)} fill={uniq.length ? "#e2e8f0" : "#7c8799"}
                    fontWeight={uniq.length ? 600 : 400} stroke="#04060b" strokeWidth={fs(3)} paintOrder="stroke"
                    style={{ fontFamily: uniq.length ? "JetBrains Mono, monospace" : undefined }}>{label}</text>
            </g>
          );
        })}
      </svg>

      {/* time window */}
      <div className="absolute top-2 left-2 flex items-center gap-0.5 bg-[#0b0d14e6] border border-[#1f2230] rounded p-0.5 text-[10px] font-mono">
        {(Object.keys(WIN_H) as Win[]).map((k) => (
          <button key={k} onClick={() => setWin(k)}
                  className={`px-2 py-0.5 rounded ${win === k ? "bg-[#1d4ed8] text-white" : "text-fg-muted hover:text-fg"}`}>{k === "all" ? "All" : k}</button>
        ))}
      </div>

      {/* view controls */}
      <div className="absolute top-2 right-2 flex flex-col items-end gap-1">
        <div className="flex gap-0.5 bg-[#0b0d14e6] border border-[#1f2230] rounded p-0.5 text-[10px] font-mono">
          <span className="px-2 py-0.5 rounded bg-[#1d4ed8] text-white">2D</span>
          {onGlobe && <button onClick={onGlobe} className="px-2 py-0.5 rounded text-fg-muted hover:text-fg">3D</button>}
        </div>
        <div className="flex flex-col bg-[#0b0d14e6] border border-[#1f2230] rounded text-[12px] text-fg-muted">
          <button onClick={() => zoomAt(0.7)} className="w-6 h-6 hover:text-fg" title="Zoom in">+</button>
          <button onClick={() => zoomAt(1 / 0.7)} className="w-6 h-6 hover:text-fg border-t border-[#1f2230]" title="Zoom out">−</button>
          <button onClick={() => setView(home(size.w, size.h))} className="w-6 h-6 hover:text-fg border-t border-[#1f2230] text-[10px]" title="Back to India">⌂</button>
        </div>
        <button onClick={() => setShowLayers(!showLayers)}
                className="bg-[#0b0d14e6] border border-[#1f2230] rounded px-2 py-0.5 text-[10px] text-fg-muted hover:text-fg">Layers {showLayers ? "▴" : "▾"}</button>
        {showLayers && (
          <div className="bg-[#0b0d14f0] border border-[#1f2230] rounded p-2 flex flex-col gap-1">
            {LAYER_LABEL.map(([k, label, c]) => (
              <label key={k} className="flex items-center gap-1.5 text-[10px] text-fg-muted cursor-pointer">
                <input type="checkbox" checked={layers[k]} onChange={(e) => setLayers({ ...layers, [k]: e.target.checked })} className="!p-0 w-3 h-3" />
                <span className="w-2 h-2 rounded-full" style={{ background: c }} />{label}
              </label>
            ))}
          </div>
        )}
      </div>

      {/* legend */}
      <div className="absolute bottom-8 left-2 text-[9px] font-mono text-fg-dim bg-[#0b0d14cc] rounded px-2 py-1 leading-4 pointer-events-none">
        <div><span style={{ color: GREEN }}>━</span> story lifts the stock&nbsp; <span style={{ color: RED }}>━</span> story hits it</div>
        <div><span className="text-[#38bdf8]">┅</span> sea lane&nbsp; <span className="text-[#a78bfa]">━</span> oil&nbsp; <span className="text-[#2dd4bf]">━</span> gas pipeline · lit = live story on it</div>
        <div>{evs.length} stories · {Object.keys(cities).length} cities · window {win}</div>
      </div>

      {/* newest market-moving report */}
      {latest && (
        <a href={latest.url} target="_blank" rel="noopener noreferrer"
           className="absolute bottom-1.5 left-2 right-2 flex items-center gap-2 text-[10px] bg-[#0b0d14e6] border border-[#1f2230] rounded px-2 py-0.5 hover:border-[#38bdf8] truncate">
          <span className="text-accent-red font-mono animate-pulse">● LIVE</span>
          <span className="text-fg-dim font-mono shrink-0">{ago(latest.published)}</span>
          <span className="text-fg truncate">{latest.title}</span>
          <span className="text-fg-dim shrink-0">{latest.publisher || latest.source}</span>
        </a>
      )}

      {tip && (
        <div className="absolute z-20 pointer-events-none text-[11px] leading-snug bg-[#0b0d14f2] border border-[#2e3140] rounded-md px-2.5 py-2 max-w-[320px] shadow-xl"
             style={{ left: Math.min(tip.x + 14, size.w - 330), top: Math.min(tip.y + 14, size.h - 120) }}>
          {tip.body}
        </div>
      )}
    </div>
  );
}
