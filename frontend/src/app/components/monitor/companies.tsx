"use client";

import { useEffect, useMemo, useState } from "react";
import { AMBER, GREEN, RED, ago, getCompanyNews, type CompanyNews } from "@/lib/signals";
import { Panel, Pill } from "./ui";

const ORDER = ["results_due", "results", "call", "order", "deal", "rating", "management", "regulatory"];

// India company news: results, earnings calls, orders, deals, ratings, management, regulatory.
// For reading only: FIOS does not trade on these (none of it reaches the playbook).
export function CompaniesPanel() {
  const [d, setD] = useState<CompanyNews | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [kind, setKind] = useState<string>("all");
  useEffect(() => {
    const load = () => getCompanyNews().then((x) => { setD(x); setErr(null); }).catch((e) => setErr(String(e)));
    load(); const t = setInterval(load, 600_000); return () => clearInterval(t);
  }, []);
  const kinds = useMemo(() => ORDER.filter((k) => d?.items.some((r) => r.kind === k)), [d]);
  const rows = (d?.items || []).filter((r) => kind === "all" || r.kind === kind);
  const live = d ? Object.values(d.status).filter((v) => typeof v === "number").length : 0;
  return (
    <Panel title="India companies · results, calls, orders" count={d?.items.length}
      right={d && <span className="text-[9px] font-mono text-fg-dim" title={Object.entries(d.status).map(([k, v]) => `${k}: ${v}`).join("\n")}>
        {live}/{Object.keys(d.status).length} sources · {ago(d.as_of)}</span>}>
      {!d && !err && <div className="p-4 text-[11px] text-fg-dim">Reading company news…</div>}
      {err && <div className="p-4 text-[11px]" style={{ color: RED }}>{err}</div>}
      {d && (
        <div className="text-[10px]">
          <div className="px-3 py-1.5 border-b border-[#171a25] text-[9px]" style={{ color: AMBER }}>{d.note}</div>
          <div className="px-3 py-1.5 flex flex-wrap gap-1 border-b border-[#171a25]">
            {["all", ...kinds].map((k) => (
              <button key={k} onClick={() => setKind(k)}
                className={`px-1.5 py-[1px] rounded border text-[9px] ${kind === k ? "border-fg-muted text-fg" : "border-[#1f2230] text-fg-dim"}`}>
                {k === "all" ? "All" : d.items.find((r) => r.kind === k)?.label}
              </button>))}
          </div>
          {kind !== "all" && d.history[kind] && (
            <div className="px-3 py-1.5 border-b border-[#171a25] text-[9px] text-fg-dim">Past year: {d.history[kind]}</div>)}
          {rows.length === 0 && <div className="px-3 py-2 text-fg-dim">No company news for the covered stocks in the last 36 hours.</div>}
          {rows.map((r, i) => (
            <a key={i} href={r.url} target="_blank" rel="noreferrer" title={d.history[r.kind]}
              className="block px-3 py-1.5 border-b border-[#171a25] hover:bg-[#121522]">
              <div className="flex items-center gap-1.5">
                <Pill color={r.tone > 0 ? GREEN : r.tone < 0 ? RED : "#6b7080"}>{r.label}</Pill>
                <span className="font-mono text-fg">{r.stocks.join(", ")}</span>
                <span className="ml-auto font-mono text-[9px] text-fg-dim">{ago(r.published)}</span>
              </div>
              <div className="mt-0.5 text-fg-muted">{r.title}</div>
              <div className="text-[9px] text-fg-dim">{r.publisher}{r.sources > 1 ? ` + ${r.sources - 1} more` : ""}</div>
            </a>))}
        </div>)}
    </Panel>
  );
}
