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
  market?: { ist: string; open: boolean; pre_open: boolean; label: string; holiday?: string };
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

/** Static mode (GitHub Pages): data bundle published by a scheduled job, tools run in the browser. */
export const STATIC = process.env.NEXT_PUBLIC_STATIC === "1";
export const BASE = process.env.NEXT_PUBLIC_BASE_PATH || "";
const staticJson = async <T,>(name: string, bust = true): Promise<T> => {
  const res = await fetch(`${BASE}/data/${name}${bust ? `?t=${Date.now()}` : ""}`, { cache: "no-store" });
  if (!res.ok) throw new Error(`data ${name}: ${res.status}`);
  return res.json();
};

export const getSnapshot = () =>
  STATIC ? staticJson<Snapshot>("snapshot.json") : fetchApi<Snapshot>("/api/signals/snapshot");
export type Wire = { fetched_at: string | null; signals_at?: string | null; pending_rebuild: boolean;
  items: (Headline & { seen_at?: string | null })[] };
export const getWire = () => fetchApi<Wire>("/api/signals/wire");
export const refreshSignals = () =>
  STATIC ? Promise.resolve({}) : fetchApi("/api/signals/refresh", { method: "POST" });
export const getDrivers = () =>
  STATIC ? staticJson<DriverInfo[]>("drivers.json", false) : fetchApi<DriverInfo[]>("/api/signals/drivers");

let simCache: Promise<Record<string, { up: SimResult; down: SimResult }>> | null = null;
export const simulate = async (driver: string, move: number): Promise<SimResult> => {
  if (!STATIC) return fetchApi<SimResult>(`/api/signals/simulate?driver=${encodeURIComponent(driver)}&move=${move}`);
  simCache = simCache || staticJson("simulations.json");
  const all = await simCache;
  const base = all[driver]?.[move >= 0 ? "up" : "down"];
  if (!base) throw new Error("unknown driver");
  const k = Math.abs(move); // implied moves are linear in the proxy move (beta x move)
  return {
    ...base,
    move,
    signals: base.signals.map((s) => ({
      ...s,
      implied_move_pct: s.implied_move_pct == null || !base.proxy ? s.implied_move_pct
        : Math.round(s.implied_move_pct * k * 100) / 100,
    })),
  };
};

// "Analyze any text" runs the real Python engine in the browser via Pyodide.
let py: Promise<any> | null = null;
const PY_FILES = ["__init__.py", "drivers.py", "engine.py", "geo.py", "universe.py", "sources.py"];
function loadEngine(): Promise<any> {
  if (py) return py;
  py = (async () => {
    const w = window as any;
    if (!w.loadPyodide) {
      await new Promise<void>((ok, bad) => {
        const sc = document.createElement("script");
        sc.src = "https://cdn.jsdelivr.net/pyodide/v0.27.2/full/pyodide.js";
        sc.onload = () => ok();
        sc.onerror = () => bad(new Error("could not load Pyodide"));
        document.head.appendChild(sc);
      });
    }
    const pyodide = await w.loadPyodide({ indexURL: "https://cdn.jsdelivr.net/pyodide/v0.27.2/full/" });
    pyodide.FS.mkdirTree("/fios/app/signals");
    pyodide.FS.writeFile("/fios/app/__init__.py", "");
    for (const f of PY_FILES) {
      const src = await (await fetch(`${BASE}/py/${f}`)).text();
      pyodide.FS.writeFile(`/fios/app/signals/${f}`, src);
    }
    const [betas, snap] = await Promise.all([staticJson<any>("betas.json", false), staticJson<Snapshot>("snapshot.json")]);
    pyodide.globals.set("BETAS_JSON", JSON.stringify(betas));
    pyodide.globals.set("MACRO_JSON", JSON.stringify(Object.fromEntries((snap.macro || []).map((m: any) => [m.id, m]))));
    await pyodide.runPythonAsync(`
import sys, types, json
sys.path.insert(0, "/fios")
sys.modules.setdefault("httpx", types.ModuleType("httpx"))
from datetime import datetime, timezone
from app.signals.engine import build_events, expand_signals
from app.signals.geo import locate
from app.signals.sources import Item
_BETAS = json.loads(BETAS_JSON); _MACRO = json.loads(MACRO_JSON)
def fios_analyze(text):
    geo = locate(text)
    item = Item(source="manual", title=text[:300], text=text, url="", published=datetime.now(timezone.utc),
                credibility=0.7, india=True, lat=geo[0] if geo else None, lng=geo[1] if geo else None,
                country=geo[2] if geo else "")
    events = build_events([item])
    for e in events:
        expand_signals(e, _BETAS, _MACRO)
    return json.dumps({"events": [e.to_dict() for e in events],
                       "note": None if events else "No known market driver or listed company detected in this text."}, default=str)
`);
    return pyodide;
  })();
  py.catch(() => { py = null; });
  return py;
}

export const analyzeText = async (text: string): Promise<{ events: SignalEvent[]; note: string | null }> => {
  if (!STATIC)
    return fetchApi("/api/signals/analyze", { method: "POST", body: JSON.stringify({ text }) });
  const pyodide = await loadEngine();
  pyodide.globals.set("FIOS_TEXT", text);
  return JSON.parse(await pyodide.runPythonAsync("fios_analyze(FIOS_TEXT)"));
};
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
  const sec = Math.floor((Date.now() - new Date(ts).getTime()) / 1000);
  if (sec < 5) return "now";
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return h < 48 ? `${h}h` : `${Math.floor(h / 24)}d`;
}

export const pct = (v?: number | null, digits = 2) =>
  v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`;

// ── Monte Carlo trade ideas ──
export interface TradePlan {
  side: "long" | "short"; entry: number; target: number; stop: number; target_pct: number; stop_pct: number;
  p_target: number; p_stop: number; expectancy_pct: number; win_rate: number;
}
export interface Idea {
  ticker: string; name: string; sector: string; price: number; horizon_days: number; paths: number;
  action: "STRONG BUY" | "BUY" | "HOLD" | "SELL" | "STRONG SELL"; reason: string;
  p_up: number; expected_return_pct: number; median_return_pct: number;
  range_pct: { p5: number; p25: number; p75: number; p95: number };
  var95_pct: number; cvar95_pct: number | null; daily_vol_pct: number; event_move_pct: number; edge_sigma: number;
  plan: TradePlan; drivers: string[]; why: string[];
  track?: { label: string; verdict: "reliable" | "paper" | "unproven" | "untested"; n?: number; hit?: number; avg_pct?: number; days_positive?: number } | null;
  signal: { net?: number; bias?: string; confidence?: number; conflicted?: boolean; implied_move_pct?: number | null; reaction_pct?: number | null };
  fan?: { day: number; p5: number; p25: number; p50: number; p75: number; p95: number }[];
  histogram?: { x: number; n: number }[];
  sample_paths?: number[][];
  history?: number[];
}
export const getIdeas = (horizon = 5) =>
  fetchApi<{ generated_at: string; horizon_days: number; ideas: Idea[] }>(`/api/signals/ideas?horizon=${horizon}`);
export const getMonteCarlo = (ticker: string, horizon = 5, paths = 5000) =>
  fetchApi<Idea>(`/api/signals/montecarlo/${encodeURIComponent(ticker)}?horizon=${horizon}&paths=${paths}`);
export const actionColor = (a: string) =>
  a.includes("BUY") ? GREEN : a.includes("SELL") ? RED : "#8b93a7";

export interface TrackRecord {
  period: [string, string]; trading_days: number; stock_days: number; min_net: number;
  calls: Record<string, { n: number; hit: number; avg_pct: number; t: number; verdict: string; days_positive: number }>;
  weak_signals: { n: number; hit: number };
}
export const getTrackRecord = () => fetchApi<TrackRecord>("/api/signals/track-record");

export type PlaybookCall = {
  ticker: string; name: string; sector: string; horizon_days: number; action: string; p_up: number;
  edge_sigma: number; price: number; plan: TradePlan; range_pct: Record<string, number>;
  signal: { net: number; bias: string; conflicted: boolean; reaction_pct?: number | null; stale?: number | null };
  drivers: string[]; headlines: string[]; jev_p?: number | null; tradable: boolean; blocked_by: string[];
  grade?: "proven" | "paper" | "none";
  order?: Order | null; orders?: Order[]; books?: ("rule" | "learner")[];
  open_condition?: { max_gap_against_pct: number; text: string } | null;
  record?: { test?: { n: number; hit: number; avg_pct: number; t_day: number }; train?: any; verdict?: string } | null;
  rank?: { by: string; position: number; of: number; top: number; value?: number | null; tilt?: number; score?: number };
  limit?: { price: number; gap_pct: number; any_open: boolean; prev_close: number; text: string } | null;
  learner?: { pred_pct: number; limit_gap_pct: number | null } | null;
  why: string[];
};
export type PlaybookWatch = {
  ticker: string; name: string; sector: string; net: number; bias: string; price?: number; change_pct?: number;
  drivers: string[]; expected_move_1d_pct?: number | null; call_1d?: string; call_5d?: string;
  tradable: boolean; blocked_by: string[];
};
export type Playbook = {
  generated_at: string; market: { label: string; open: boolean; ist: string }; mode: "live" | "next_session";
  session: string; context: { vix?: number; vix_pct?: number; nifty_tr5?: number; nifty_tr20?: number };
  rules_period?: string[]; rules_note?: string; trades: PlaybookCall[]; watch: PlaybookWatch[];
  grade?: "proven" | "paper" | "none"; grade_note?: Record<string, string>;
  capital_plan?: { capital: number; leverage: number; buying_power?: number; per_trade?: number; orders: Order[];
    exposure?: number; worst_case_rs?: number; how?: string; note?: string;
    charges_rs?: number; charges_pct?: number | null; cost_check?: string | null;
    per_trade_by_book?: Partial<Record<"rule" | "learner", number>>; book_share?: Record<"rule" | "learner", number>;
    paused?: Partial<Record<"rule" | "learner", string>>;
    account?: { start: number; realised_pnl: number; equity: number; month?: string; month_pnl?: number; month_pct?: number | null } };
  market_condition?: { text: string; nifty_max_gap_pct?: number } | null;
  plan_status?: PlanStatus;
  decision?: Decision;
};
export type Decision = { state: "trade" | "late_ok" | "late_small" | "too_late" | "no_trade" | "provisional" | "closed";
  headline: string; detail: string; orders: Order[]; count: number; final: boolean; locked_at?: string;
  skip_if_nifty_above?: number | null; idle_tip?: string; rule_skipped?: string };
export type Order = { ticker: string; side: string; qty: number; price: number; value: number; stop_pct?: number;
  stop_price?: number; max_loss_rs?: number; charges_rs?: number; skip?: string;
  order_type?: "LIMIT"; limit_price?: number; limit_gap_pct?: number; any_open?: boolean;
  book?: "rule" | "learner"; paper?: boolean; size?: number; size_why?: string };
export const getPlaybook = () => fetchApi<Playbook>("/api/signals/playbook");
export type Learning = { live_days: number; seed_days: number; how: string;
  today?: { date: string; candidates: number; post_lock: number; recorded_at?: string; rebuilt?: boolean } | null;
  groups: Record<string, { n: number; avg_pct: number; win: number }>;
  background?: { date: string; learner_on: boolean; killed: boolean; month_gap_pct: number; log: string;
    guard: { learner_on: boolean; days: number; learner_pct: number; frozen_pct: number; why: string };
    memory: { sector: string; avg_pct: number; n: number; tilt: number }[] } | null;
  latest?: { date: string; cands: { t: string; net: number; vel: number | null; pct: number; group: string; why: string | null }[];
    post: { t: string; net: number; at?: string; pct: number }[] } | null;
  rule?: { month: string; rule: { min_net: number; k: number; vix: number | null; ngap: number | null; trend: number | null };
    past_t: number; days: number; live_days: number; seed_days: number; avg_day_pct?: number; picked_at?: string } | null };
export const getLearning = () => fetchApi<Learning>("/api/signals/learning");

export type Physical = {
  layers: {
    chokepoints?: { name: string; date: string; last7: number; base90: number; change: number | null; year_ago?: number; yoy?: number | null }[];
    thermal?: { site: string; last24h: number; daily_base: number; frp_24h: number; frp_base: number; spike: boolean }[];
    disasters?: { name?: string; countries?: string[]; level?: string; type?: string; from?: string }[];
    weather?: { type: string; place: string; tmax_next?: number; rain_7d_mm?: number }[];
  };
  status: Record<string, { ok: boolean; detail: string }>;
  alerts: { title: string; hits: [string, number, number][]; published: string }[];
  prices: Record<string, { id: string; label: string; price?: number; change_pct?: number }>;
  note: string;
};
export const getPhysical = () => fetchApi<Physical>("/api/signals/physical");

export type CommodityHorizon = { p_up: number; p_rule: number; p_jev?: number | null; call: "UP" | "DOWN" | "FLAT" | "NO EDGE";
  edge?: "proven" | "base_rate" | "none"; p_reading?: number;
  base?: { base_rate?: number; test_rate?: number; first_day?: string; base_test?: { n?: number; hit?: number; z?: number; brier?: number } } | null;
  proven?: boolean; inputs?: string[] | null; tested?: { rule: boolean; jev: boolean } | null;
  record?: Record<string, { n?: number; hit?: number; avg_pct?: number; t_indep?: number }> | null };
export type Commodity = {
  id: string; name: string; price: number;
  features: { news: number; news_raw: number; momentum: number; macro: number; physical: number; score: number;
    ret5?: number | null; ret20?: number | null; macro_parts: Record<string, number>; physical_change?: number;
    why: { label: string; push: number; headlines: string[] }[] };
  jev?: { up5?: number | null; up20?: number | null } | null;
  outlook: Record<"5" | "20", CommodityHorizon>;
  check?: Record<"5" | "20", CommodityCheck>;
  stocks: { ticker: string; name: string; sign: number; weight: number; why: string; index?: boolean }[];
};
export type Outlook = { generated_at: string; commodities: Commodity[]; weights: Record<string, number>;
  flows: Record<string, { label: string; date: string; last7_t: number; base90_t: number; change: number | null; yoy?: number | null }>;
  calibration_period?: string[] };
export const getOutlook = () => fetchApi<Outlook>("/api/signals/outlook");

export type CheckStats = { n: number; calls: number; hit: number | null; brier: number | null };
export type BtStats = { n: number; calls?: number; hit?: number | null; brier?: number; avg_pct?: number | null };
export type CommodityCheck = { live?: CheckStats | null; live_challenger?: CheckStats | null; promoted: boolean;
  p_challenger?: number | null; shown: "outlook" | "challenger";
  backtest?: Record<"early" | "test", Record<"outlook" | "challenger", BtStats>> | null };
export type CommodityCheckReport = { as_of: string; pending: number; recorded_days: number; how: string;
  backtest_note?: string;
  summary: { key: string; h: string; live: CheckStats; live_challenger: CheckStats; promoted: boolean;
    inputs: Record<string, { n: number; right: number | null }> }[];
  recent: { day: string; key: string; name: string; h: string; on: string; call: string; p: number; ret: number;
    hit: boolean | null; text: string; wrong: string[] }[] };
export const getOutlookCheck = () => fetchApi<CommodityCheckReport>("/api/signals/outlook/check");

export type ReactionStock = { ticker: string; name: string; sector: string; gap_pct: number; now_pct: number; since_open_pct: number;
  high_pct: number; fios_read: string | null; fios_net: number | null; fios_agrees: boolean | null; news: string | null;
  short_from_open_pct?: number };
export type ReactionGroup = { name: string; stocks: number; gap_pct: number; now_pct: number; faded_pct: number; top: string };
export type Reaction = { building?: boolean; note?: string; session?: string; stocks?: number; age_s?: number | null;
  breadth?: { up: number; down: number; avg_gap_pct: number; avg_now_pct: number };
  themes?: ReactionGroup[]; sectors?: ReactionGroup[]; up?: ReactionStock[]; down?: ReactionStock[];
  gap_fade?: { rule: string; status: string; backtest: string; stocks: ReactionStock[]; avg_pct: number | null } };
export const getReaction = () => fetchApi<Reaction>("/api/signals/reaction");
export type Health = { problems: { level: "fail" | "warn"; text: string }[] };
export const getHealth = () => fetchApi<Health>("/api/signals/health");

export type CompanyNewsRow = { title: string; url: string; publisher: string; published: string; kind: string; label: string;
  tone: number; stocks: string[]; sources: number };
export type CompanyNews = { as_of: string; items: CompanyNewsRow[]; by_stock: Record<string, number[]>;
  status: Record<string, number | string>; history: Record<string, string>; note: string };
export const getCompanyNews = () => fetchApi<CompanyNews>("/api/signals/company-news");

export type RulesDaily = { hedged: [string, number, number][]; plain: [string, number, number][]; test_from: string };
export type RulesConfig = { period?: string[]; calls?: Record<string, { tradable: boolean; test?: { hit?: number; avg_pct?: number; t_day?: number; n?: number }; daily?: RulesDaily; rank?: { by: string; top: number; daily?: RulesDaily } }> };
export const getRules = () => fetchApi<RulesConfig>("/api/signals/rules");

export type LivePrice = { price?: number; change_pct?: number; day_open?: number; day_high?: number; day_low?: number; time?: number };
export type Live = { ts: string; market: { open: boolean; label: string }; prices: Record<string, LivePrice>; signals_at?: string };
export const getLive = (tickers: string[] = []) => fetchApi<Live>(`/api/signals/live?tickers=${encodeURIComponent(tickers.join(","))}`);

export type LedgerTrade = { ticker: string; name: string; action: string; side: number; net: number; rank?: number;
  plan?: { stop_pct?: number; target_pct?: number }; status: "pending" | "live" | "closed" | "not_filled" | "skipped" | "unscored"; entry?: number | null; exit?: number; open?: number; why?: string; limit_price?: number;
  pnl_pct?: number; vs_nifty_pct?: number; win?: boolean; stop_touched?: boolean; target_touched?: boolean; drivers?: string[];
  qty?: number | null; pnl_rs?: number; book?: "rule" | "learner"; paper?: boolean; model?: string;
  placed?: boolean; exit_how?: "15:15" | "close-est" | "stop" | "now" | "close"; charges_rs?: number; cost_pct?: number; stopped?: boolean;
  if_placed?: { entry: number; exit: number; pnl_pct: number; win: boolean; status: string; pnl_rs?: number; exit_how?: string; stopped?: boolean } | null };
export type BookCheck = { trades: number; placed: number; pnl_rs: number; avg_pct?: number; win?: number; fill_rate?: number; z?: number;
  trades_to_prove?: number; verdict: "early" | "on_track" | "watch" | "review" | "stop"; say: string;
  expect: { avg_pct?: number; sd_pct?: number; win?: number; fill_rate?: number } };
export type LedgerDay = { date: string; recorded_at: string; when: "preopen" | "late"; trades: LedgerTrade[]; day_pnl_pct?: number | null };
export type Ledger = { days: LedgerDay[]; summary: { days: number; trades: number; storage: string; hit?: number; avg_pct?: number;
  sum_pct?: number; preopen_only_hit?: number | null; last20_wins?: number; kill_switch?: boolean; pnl_rs?: number;
  kill?: Partial<Record<"rule" | "learner", { trades: number; wins: number; on: boolean }>>;
  check?: Partial<Record<"rule" | "learner", BookCheck>>;
  signal?: { orders: number; right: number | null; avg_pct: number | null;
    kept_out: { orders: number; right: number | null; avg_pct: number | null; pnl_rs: number } } } };
export const getLedger = () => fetchApi<Ledger>("/api/signals/ledger");

export type FearPick = { ticker: string; name: string; action: string; entry?: number; exit?: number; net_pct?: number; to?: string; status?: string };
export type FearBasket = { date: string; status: "pending" | "open" | "closed" | "none"; exit_day?: string | null; net_pct?: number; pnl_rs?: number; picks: FearPick[] };
export type FearLedger = { baskets: FearBasket[]; summary: { fear_days: number; baskets: number; closed: number; avg_net_pct?: number;
  win_rate?: number; as_traded_rs?: number; as_traded_baskets?: number; paper_only: boolean;
  backtest: { baskets: number; net_avg_pct: number; t: number; win_rate: number; note: string } } };
export const getFearLedger = () => fetchApi<FearLedger>("/api/signals/ledger/fear");

export function notify(title: string, body: string) {
  try {
    if (typeof window !== "undefined" && "Notification" in window && Notification.permission === "granted") new Notification(title, { body });
  } catch {}
}

export interface PlanStatus {
  state: "provisional" | "final";
  session: string;
  locks_at: string;
  locked_at?: string;
  when?: string;
  orders?: Order[];
  trades?: { ticker: string; action: string; qty?: number; ref_price?: number }[];
}
