import { fetchApi } from "@/lib/api";

export interface Beta {
  beta: number;
  corr: number;
  n: number;
  t: number;
  proxy?: string;
  proxy_label?: string;
  lagged?: boolean;
}

export interface StockSignal {
  ticker: string;
  name: string;
  sector: string;
  direction: number;
  score: number;
  kind: "direct" | "indirect";
  path: string[];
  why: string;
  confidence: number | null;
  beta: Beta | null;
  implied_move_pct: number | null;
  implied_basis?: string;
  flags: string[];
}

export interface IndexSignal {
  symbol: string;
  name: string;
  direction: number;
  score: number;
  why: string;
  path: string[];
}

export interface EvidenceItem {
  title: string;
  url: string;
  publisher: string;
  source: string;
  published: string;
  credibility: number;
  evidence: string;
}

export interface SignalEvent {
  id: string;
  driver: string;
  direction: number;
  title: string;
  label: string;
  category: string;
  first_seen: string | null;
  last_seen: string | null;
  intensity: number;
  confidence: number;
  confidence_parts: Record<string, number>;
  sources: number;
  n_items: number;
  lat: number | null;
  lng: number | null;
  country: string;
  tone: number | null;
  signals: StockSignal[];
  indices: IndexSignal[];
  items: EvidenceItem[];
  chain: string[];
  brief?: string | null;
}

export interface BoardRow {
  ticker: string;
  name: string;
  sector: string;
  net: number;
  bull: number;
  bear: number;
  bias: "bullish" | "bearish" | "mixed";
  conflicted: boolean;
  confidence: number;
  implied_move_pct: number | null;
  events: { event_id: string; label: string; direction: number; score: number; why: string; kind: string }[];
  price?: number;
  change_pct?: number;
  spark?: number[];
  reaction?: "confirming" | "against" | "flat";
  reaction_pct?: number;
  reaction_since?: string;
}

export interface Quote {
  price?: number;
  prev_close?: number;
  change_pct?: number | null;
  spark?: number[];
}

export interface IndexRow extends Quote {
  symbol: string;
  name: string;
  net: number;
  bias: "bullish" | "bearish" | "neutral";
}

export interface MacroRow extends Quote {
  id: string;
  label: string;
}

export interface Headline {
  title: string;
  url: string;
  publisher: string;
  published: string;
  source: string;
  drivers: string[];
  credibility: number;
  lat: number | null;
  lng: number | null;
}

export interface ConflictEvent {
  id: string;
  type: string;
  root: string;
  actor1: string;
  actor2: string;
  place: string;
  country: string;
  lat: number;
  lng: number;
  goldstein: number;
  mentions: number;
  tone: number;
  url: string;
  headline: string;
  ts: string;
}

export interface SourceStatus {
  ok: boolean | null;
  last: string | null;
  detail: string;
  every?: string;
}

export interface Snapshot {
  generated_at: string | null;
  status: string;
  market?: { ist: string; open: boolean; pre_open: boolean; label: string };
  events: SignalEvent[];
  board: BoardRow[];
  indices?: IndexRow[];
  macro?: MacroRow[];
  headlines?: Headline[];
  conflicts?: ConflictEvent[];
  sources?: Record<string, SourceStatus>;
  counts?: { items_36h: number; events: number; drivers: number };
}

export interface DriverInfo {
  id: string;
  name: string;
  category: string;
  proxy: string | null;
  proxy_label: string | null;
  up_label: string;
  down_label: string;
  event_like: boolean;
}

export interface SimResult {
  driver: string;
  name: string;
  move: number;
  proxy: string | null;
  signals: (Omit<StockSignal, "path" | "confidence">)[];
  indices: IndexSignal[];
  chain: string[];
}

export const getSnapshot = () => fetchApi<Snapshot>("/api/signals/snapshot");
export const refreshSignals = () => fetchApi("/api/signals/refresh", { method: "POST" });
export const getDrivers = () => fetchApi<DriverInfo[]>("/api/signals/drivers");
export const simulate = (driver: string, move: number) =>
  fetchApi<SimResult>(`/api/signals/simulate?driver=${encodeURIComponent(driver)}&move=${move}`);
export const analyzeText = (text: string) =>
  fetchApi<{ events: SignalEvent[]; note: string | null }>("/api/signals/analyze", {
    method: "POST",
    body: JSON.stringify({ text }),
  });
export const getStock = (ticker: string) => fetchApi<any>(`/api/signals/stock/${encodeURIComponent(ticker)}`);

/** Market bias of an event for India: net of its stock + index signals. */
export function eventBias(e: SignalEvent): number {
  const nifty = e.indices.find((i) => i.symbol === "NIFTY50");
  if (nifty) return nifty.direction;
  const net = e.signals.reduce((a, s) => a + s.direction * s.score, 0);
  return net > 0.01 ? 1 : net < -0.01 ? -1 : 0;
}

export const GREEN = "#22c55e";
export const RED = "#ef4444";
export const AMBER = "#f59e0b";
export const dirColor = (d: number) => (d > 0 ? GREEN : d < 0 ? RED : AMBER);

export function ago(ts?: string | null): string {
  if (!ts) return "";
  const m = Math.floor((Date.now() - new Date(ts).getTime()) / 60000);
  if (m < 1) return "now";
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return h < 48 ? `${h}h` : `${Math.floor(h / 24)}d`;
}

export const pct = (v?: number | null, digits = 2) =>
  v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`;
