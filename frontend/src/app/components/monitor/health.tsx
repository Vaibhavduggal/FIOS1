"use client";

import { useEffect, useState } from "react";
import { AMBER, RED, getHealth, type Health } from "@/lib/signals";

// Problems that cost trades (no weekday wake on the Mac, on battery, a late lock): impossible to miss.
export function HealthBanner() {
  const [h, setH] = useState<Health | null>(null);
  useEffect(() => {
    const load = () => getHealth().then(setH).catch(() => {});
    load();
    const t = setInterval(load, 300_000);
    return () => clearInterval(t);
  }, []);
  if (!h?.problems?.length) return null;
  return (
    <div className="shrink-0 px-3 py-1 border-b border-[#3a1a1a] bg-[#1a0d0d] space-y-0.5">
      {h.problems.map((p) => (
        <div key={p.text} className="text-[11px]" style={{ color: p.level === "fail" ? RED : AMBER }}>⚠ {p.text}</div>
      ))}
    </div>
  );
}
