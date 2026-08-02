"use client";

import { useEffect, useRef, useState } from "react";
import Globe, { type GlobeMethods } from "react-globe.gl";
import type { IntelligenceEvent } from "@/lib/api";

const EARTH_IMAGE = "//unpkg.com/three-globe/example/img/earth-night.jpg";
const BUMP_IMAGE = "//unpkg.com/three-globe/example/img/earth-topology.png";
const SKY_IMAGE = "//unpkg.com/three-globe/example/img/night-sky.png";

const INDIA: [number, number] = [20.5937, 78.9629];

function dotColor(direction?: string): string {
  if (!direction) return "#6b7080";
  const d = direction.toLowerCase();
  if (d === "positive" || d === "beneficiary") return "#22c55e";
  if (d === "negative" || d === "negative exposure") return "#ef4444";
  if (d === "mixed" || d === "uncertain") return "#f59e0b";
  return "#6b7080";
}

interface GlobeViewProps {
  events: IntelligenceEvent[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}

export default function GlobeView({ events, selectedId, onSelect }: GlobeViewProps) {
  const globeRef = useRef<GlobeMethods | undefined>(undefined);
  const containerRef = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const ro = new ResizeObserver((entries) => {
      const rect = entries[0].contentRect;
      setSize({ width: rect.width, height: rect.height });
    });
    ro.observe(el);
    setSize({ width: el.clientWidth, height: el.clientHeight });
    return () => ro.disconnect();
  }, []);

  const mappable = (events || []).filter((e) => e.lat != null && e.lng != null);

  const points = mappable.map((e) => ({
    ...e,
    radius: e.confidence != null ? Math.min(0.45, 0.12 + e.confidence * 0.55) : 0.25,
    color: dotColor(e.impact_direction),
  }));

  const arcs = mappable.map((e) => ({
    startLat: e.lat,
    startLng: e.lng,
    endLat: INDIA[0],
    endLng: INDIA[1],
    color: dotColor(e.impact_direction),
  }));

  const rings = mappable.map((e) => ({
    lat: e.lat,
    lng: e.lng,
    color: dotColor(e.impact_direction),
  }));

  const tooltip = (d: any): string => {
    const ev: IntelligenceEvent = d as IntelligenceEvent;
    const stocks: any[] = (ev as any).affected_stocks || [];
    const dirColor = dotColor(ev.impact_direction);
    const pos = stocks.filter((s) => s.positive_or_negative === "positive").length;
    const neg = stocks.filter((s) => s.positive_or_negative === "negative").length;
    const sectors = (ev.sectors || []).slice(0, 4);
    const top = stocks.slice(0, 5);
    return `
      <div style="font-family:Inter,system-ui;background:#0d0f16;border:1px solid #2e3140;border-radius:8px;padding:10px 12px;max-width:300px;box-shadow:0 4px 16px rgba(0,0,0,.6);color:#e2e4e9">
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
          <span style="width:8px;height:8px;border-radius:99px;background:${dirColor};display:inline-block"></span>
          <span style="font-size:10px;text-transform:uppercase;letter-spacing:.08em;color:#6b7080">
            ${ev.geography} · ${(ev.event_type || "").replace("_", " ")}
          </span>
        </div>
        <div style="font-size:12px;font-weight:600;line-height:1.35;margin-bottom:6px">${ev.factual_summary}</div>
        ${
          sectors.length
            ? `<div style="display:flex;flex-wrap:wrap;gap:4px;margin-bottom:6px">${sectors
                .map(
                  (s: string) =>
                    `<span style="font-size:10px;background:#1a1d27;border:1px solid #2e3140;border-radius:99px;padding:1px 7px;color:#b0b3bc">${s}</span>`,
                )
                .join("")}</div>`
            : ""
        }
        ${
          stocks.length
            ? `<div style="font-size:10px;text-transform:uppercase;letter-spacing:.08em;color:#6b7080;margin-bottom:4px">
                 ${stocks.length} stocks · <span style="color:#22c55e">▲${pos}</span> <span style="color:#ef4444">▼${neg}</span>
               </div>
               ${top
                 .map(
                   (s: any) =>
                     `<div style="display:flex;justify-content:space-between;gap:10px;font-size:11px;padding:2px 0;border-bottom:1px solid #1a1d27">
                        <span style="font-family:'JetBrains Mono',monospace;font-weight:600;color:${
                          s.positive_or_negative === "positive" ? "#22c55e" : s.positive_or_negative === "negative" ? "#ef4444" : "#f59e0b"
                        }">${s.ticker}</span>
                        <span style="color:#b0b3bc;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:150px">${s.company_name}</span>
                      </div>`,
                 )
                 .join("")}`
            : '<div style="font-size:11px;color:#6b7080">No stock impact yet</div>'
        }
        <div style="font-size:10px;color:#6b7080;margin-top:6px">confidence ${ev.confidence != null ? Math.round(ev.confidence * 100) : "?"}% · hover to inspect</div>
      </div>
    `;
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
          backgroundImageUrl={SKY_IMAGE}
          showAtmosphere
          atmosphereColor="#3b82f6"
          atmosphereAltitude={0.18}
          onGlobeReady={() => {
            const g = globeRef.current;
            if (g) {
              const c = g.controls();
              c.autoRotate = true;
              c.autoRotateSpeed = 0.4;
              g.pointOfView({ lat: 22, lng: 45, altitude: 2.2 }, 0);
            }
          }}
          pointsData={points}
          pointLat={(d: any) => d.lat}
          pointLng={(d: any) => d.lng}
          pointColor={(d: any) => d.color}
          pointAltitude={0.02}
          pointRadius={(d: any) => d.radius}
          pointsMerge
          pointLabel={tooltip}
          onPointHover={(point) => {
            document.body.style.cursor = point ? "pointer" : "default";
          }}
          onPointClick={(point: any) => onSelect(point.id)}
          ringsData={rings}
          ringLat={(d: any) => d.lat}
          ringLng={(d: any) => d.lng}
          ringColor={(d: any) => (t: number) => `rgba(${hexToRgb(d.color)},${1 - t})`}
          ringMaxRadius={2.5}
          ringPropagationSpeed={1.2}
          ringRepeatPeriod={1800}
          arcsData={arcs}
          arcStartLat={(d: any) => d.startLat}
          arcStartLng={(d: any) => d.startLng}
          arcEndLat={(d: any) => d.endLat}
          arcEndLng={(d: any) => d.endLng}
          arcColor={(d: any) => d.color}
          arcAltitudeAutoScale={0.4}
          arcStroke={0.25}
          arcDashLength={0.35}
          arcDashGap={2.2}
          arcDashAnimateTime={2200}
        />
      )}
    </div>
  );
}

function hexToRgb(hex: string): string {
  const m = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex);
  return m ? `${parseInt(m[1], 16)},${parseInt(m[2], 16)},${parseInt(m[3], 16)}` : "107,114,128";
}
