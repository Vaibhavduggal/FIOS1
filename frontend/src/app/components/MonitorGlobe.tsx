"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Globe, { type GlobeMethods } from "react-globe.gl";
import { AMBER, dirColor, eventBias, type ConflictEvent, type Headline, type SignalEvent } from "@/lib/signals";

const EARTH_IMAGE = `${process.env.NEXT_PUBLIC_BASE_PATH || ""}/globe/earth-night.jpg`;
const BUMP_IMAGE = `${process.env.NEXT_PUBLIC_BASE_PATH || ""}/globe/earth-topology.png`;
const INDIA = { lat: 21.5, lng: 78.9 };

export interface Layers {
  signals: boolean;
  conflicts: boolean;
  news: boolean;
  arcs: boolean;
}

interface Props {
  events: SignalEvent[];
  conflicts: ConflictEvent[];
  headlines: Headline[];
  layers: Layers;
  selectedId: string | null;
  onSelect: (id: string) => void;
}

const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);

const CONFLICT_COLOR: Record<string, string> = {
  "20": "#dc2626", "19": "#ef4444", "18": "#f97316", "17": "#fb923c", "16": "#a78bfa",
  "15": "#facc15", "14": "#fbbf24", "13": "#fde047",
};

export default function MonitorGlobe({ events, conflicts, headlines, layers, selectedId, onSelect }: Props) {
  const globeRef = useRef<GlobeMethods | undefined>(undefined);
  const containerRef = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const ro = new ResizeObserver((e) => setSize({ width: e[0].contentRect.width, height: e[0].contentRect.height }));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const sigEvents = useMemo(() => events.filter((e) => e.lat != null && e.lng != null), [events]);

  useEffect(() => {
    const ev = sigEvents.find((e) => e.id === selectedId);
    const g = globeRef.current;
    if (ev && g) {
      g.controls().autoRotate = false;
      g.pointOfView({ lat: ev.lat!, lng: ev.lng!, altitude: 1.6 }, 900);
    }
  }, [selectedId, sigEvents]);

  const points = useMemo(() => {
    const pts: any[] = [];
    if (layers.conflicts) {
      for (const c of conflicts) {
        pts.push({
          kind: "conflict", lat: c.lat, lng: c.lng, color: CONFLICT_COLOR[c.root] || AMBER,
          radius: Math.min(0.35, 0.08 + Math.log10(c.mentions + 1) * 0.12), alt: 0.005, data: c,
        });
      }
    }
    if (layers.news) {
      for (const h of headlines) {
        if (h.lat == null || h.lng == null) continue;
        pts.push({ kind: "news", lat: h.lat + (Math.random() - 0.5) * 0.6, lng: h.lng! + (Math.random() - 0.5) * 0.6,
                   color: "#38bdf8", radius: 0.12, alt: 0.01, data: h });
      }
    }
    if (layers.signals) {
      for (const e of sigEvents) {
        pts.push({ kind: "signal", lat: e.lat, lng: e.lng, color: dirColor(eventBias(e)),
                   radius: 0.25 + e.intensity * 0.55, alt: 0.03 + e.intensity * 0.12, data: e });
      }
    }
    return pts;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [layers, conflicts, sigEvents, headlines.length]);

  const rings = layers.signals
    ? sigEvents.slice(0, 12).map((e) => ({ lat: e.lat, lng: e.lng, color: dirColor(eventBias(e)), speed: 0.6 + e.intensity * 2 }))
    : [];

  const arcs = layers.arcs
    ? sigEvents
        .filter((e) => Math.abs(e.lat! - INDIA.lat) + Math.abs(e.lng! - INDIA.lng) > 8)
        .map((e) => ({ startLat: e.lat, startLng: e.lng, endLat: INDIA.lat, endLng: INDIA.lng, color: dirColor(eventBias(e)) }))
    : [];

  const label = (d: any): string => {
    const box = (inner: string) =>
      `<div style="font-family:Inter,system-ui;background:#0b0d14ee;border:1px solid #2e3140;border-radius:6px;padding:8px 10px;max-width:320px;color:#e2e4e9;font-size:11px;line-height:1.35">${inner}</div>`;
    if (d.kind === "conflict") {
      const c: ConflictEvent = d.data;
      return box(`<div style="color:${d.color};font-size:10px;text-transform:uppercase;letter-spacing:.06em">GDELT · ${esc(c.type)}</div>
        <div style="font-weight:600;margin:3px 0">${esc(c.headline || [c.actor1, c.actor2].filter(Boolean).join(" → ") || c.type)}</div>
        <div style="color:#8a8f9c">${esc(c.place)} · ${c.mentions} mentions · Goldstein ${c.goldstein}</div>`);
    }
    if (d.kind === "news") {
      const h: Headline = d.data;
      return box(`<div style="color:#38bdf8;font-size:10px;text-transform:uppercase">${esc(h.publisher || h.source)}</div>
        <div style="font-weight:600;margin-top:3px">${esc(h.title)}</div>`);
    }
    const e: SignalEvent = d.data;
    const top = e.signals.slice(0, 6)
      .map((s) => `<span style="font-family:JetBrains Mono,monospace;color:${dirColor(s.direction)};margin-right:6px">${s.direction > 0 ? "▲" : "▼"}${s.ticker}</span>`)
      .join("");
    return box(`<div style="color:${d.color};font-size:10px;text-transform:uppercase;letter-spacing:.06em">${esc(e.label)}</div>
      <div style="font-weight:600;margin:4px 0">${esc(e.title)}</div>
      <div style="margin-bottom:4px">${top}</div>
      <div style="color:#8a8f9c">intensity ${Math.round(e.intensity * 100)} · confidence ${Math.round(e.confidence * 100)}% · ${e.sources} sources</div>`);
  };

  return (
    <div ref={containerRef} className="absolute inset-0">
      {size && (
        <Globe
          ref={globeRef}
          width={size.width}
          height={size.height}
          backgroundColor="rgba(0,0,0,0)"
          globeImageUrl={EARTH_IMAGE}
          bumpImageUrl={BUMP_IMAGE}
          showAtmosphere
          atmosphereColor="#22d3ee"
          atmosphereAltitude={0.15}
          onGlobeReady={() => {
            const g = globeRef.current;
            if (g) {
              g.controls().autoRotate = true;
              g.controls().autoRotateSpeed = 0.35;
              g.pointOfView({ lat: 24, lng: 62, altitude: 2.1 }, 0);
            }
          }}
          pointsData={points}
          pointLat="lat"
          pointLng="lng"
          pointColor="color"
          pointAltitude="alt"
          pointRadius="radius"
          pointLabel={label}
          onPointHover={(p) => {
            document.body.style.cursor = p ? "pointer" : "default";
          }}
          onPointClick={(p: any) => {
            if (p.kind === "signal") onSelect(p.data.id);
            else if (p.data?.url) window.open(p.data.url, "_blank", "noopener");
          }}
          ringsData={rings}
          ringLat="lat"
          ringLng="lng"
          ringColor={(d: any) => (t: number) => `${d.color}${Math.round((1 - t) * 255).toString(16).padStart(2, "0")}`}
          ringMaxRadius={3}
          ringPropagationSpeed={(d: any) => d.speed}
          ringRepeatPeriod={1600}
          arcsData={arcs}
          arcColor="color"
          arcAltitudeAutoScale={0.45}
          arcStroke={0.35}
          arcDashLength={0.4}
          arcDashGap={1.6}
          arcDashAnimateTime={2400}
        />
      )}
    </div>
  );
}
