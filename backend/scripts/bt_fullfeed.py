"""
Full-feed strategy test: one self-learning model that looks at EVERY stock every morning and uses everything FIOS
knows before 09:15, then buys or shorts intraday. Tested exactly like live and compared with today's news-only split.

Inputs (all known before the 09:15 open; nothing from the day being traded):
  N news      FIOS's news signal per stock (direction, strength, Jev, velocity, age, sources, intensity, driver,
              sector) - the same inputs as the live self-learning model, signed by the news direction, so the
              live model is a special case of this one - plus the move since the news up to yesterday's close.
  M market    VIX level, Nifty trend, overnight global cues (S&P 500, Nasdaq, Brent, gold, USD/INR, dollar index,
              US 10-year, Nikkei, Hang Seng, US VIX, copper: last close before the open), sector x (S&P, Brent,
              USD/INR) and volatility x S&P.
  T technical the stock's own chart at yesterday's close: trend up / down (close vs EMA20 vs EMA50), 1- and 5-day
              moves, RSI14, distance from the 20-day high / low, yesterday's intraday move, volatility; and how
              the trend meets the news direction.
  F fundament yearly results (Yahoo): earnings yield, book / price, ROE, profit growth, size; each year used only
              75 days after the year ends (when it is published). Exists from mid-2023; flagged missing before.
  S satellite PortWatch tanker flows into India and inside the Gulf (7-day vs 28-day), lagged 5 days, from
              Sept 2024; x sector.
  gap         the opening price enters only as the order's limit: the model is linear in the gap, so each pick
              gets the break-even open, like live (SELL LIMIT fills if open >= limit, BUY LIMIT if open <= limit).

Each month the model is refitted on every earlier day (ridge, as live), picks the day's top 5 trades by expected
profit after costs at an unchanged open, and the account is simulated with real fills, stops, 15:15 exit, charges,
2x margin, per-book kill switch and the -6% month stop (the live account rules), from July 2022.

Usage: python scripts/bt_fullfeed.py
"""

from __future__ import annotations

import bisect
import csv
import json
import math
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_live_split as SP  # noqa: E402
from app.signals import limitlearn as LL, playbook  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER, intraday_block  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FF = ROOT / "cache" / "fullfeed"
GCLIP, COST, K = 6.0, LL.COST, LL.K
GKEYS = ["spx", "nasdaq", "brent", "gold", "usdinr", "dxy", "us10y", "nikkei", "hangseng", "usvix", "copper"]
SECTORS = sorted({s.sector for s in STOCK_BY_TICKER.values()})
NEWS_BASE = ["vix_pct", "nifty_tr5", "nifty_tr20", "abs_net", "vel", "jev", "jev_missing", "sig", "age", "log_ev",
             "log_pub", "lint"]


def f(x, d=0.0):
    try:
        v = float(x)
        return v if math.isfinite(v) else d
    except (TypeError, ValueError):
        return d


# ───────────────────────── columns ─────────────────────────

def columns():
    cols = {"N": ["has_news", "strict_pre"] + [f"s*{k}" for k in NEWS_BASE] + [f"s*sec:{s}" for s in SECTORS]
                 + [f"s*drv:{d}" for d in LL.DRIVERS],
            "M": [f"g:{k}" for k in GKEYS] + ["vix_pct", "nifty_tr5", "nifty_tr20", "sig*spx"]
                 + [f"sec:{s}*{k}" for s in SECTORS for k in ("spx", "brent", "usdinr")],
            "T": ["trend_up", "trend_dn", "ret1", "ret5", "rsi", "below_hh20", "above_ll20", "prev_oc", "sigma",
                  "s*trend_up", "s*trend_dn", "s*ret5"],
            "F": ["has_fund", "ey", "bp", "roe", "growth", "log_mcap", "s*ey", "s*bp", "s*roe", "s*growth", "s*log_mcap"],
            "S": ["has_sat", "sat_imports", "sat_gulf"] + [f"sec:{s}*sat_{k}" for s in SECTORS for k in ("imports", "gulf")],
            "G": ["gap", "gap*has_news", "gap*s", "gap*vix", "gap*trend_up", "gap*trend_dn"]}
    return cols


COLS = columns()
ORDER = [c for g in ("G", "N", "M", "T", "F", "S") for c in COLS[g]]
IDX = {c: i for i, c in enumerate(ORDER)}
GAP_COLS = [IDX[c] for c in COLS["G"]]


# ───────────────────────── data ─────────────────────────

def load_news():
    """(day, ticker) -> news row (jevsoft variant); day -> market context; day -> cache."""
    news, ctx, cache_of = {}, {}, {}
    for rows_path, cache in L.SETS:
        for r in csv.DictReader(open(ROOT / rows_path)):
            if r["variant"] != "jevsoft":
                continue
            d = r["day"]
            if d in cache_of and cache_of[d] != cache:
                continue
            cache_of[d] = cache
            if d not in ctx and r["vix_pct"] not in ("", None):
                ctx[d] = {"vix_pct": f(r["vix_pct"], 0.5), "nifty_tr5": f(r["nifty_tr5"]), "nifty_tr20": f(r["nifty_tr20"])}
            news[(d, r["ticker"])] = r
    return news, ctx, cache_of


class Px:
    """Daily bars for one stock in one cache, with the chart state known at each day's previous close."""

    def __init__(self, cache, t):
        self.px = R.prices(cache, t)
        self.ds = sorted(self.px)
        self.tech = {}
        closes, highs, lows = [], [], []
        e20 = e50 = gain = loss = None
        for i, x in enumerate(self.ds):
            o, h, lo, c = self.px[x][:4]
            if len(closes) >= 60:
                pc = closes[-1]
                rets = [math.log(closes[j] / closes[j - 1]) for j in range(len(closes) - 20, len(closes))]
                sig = max(st.pstdev(rets), 0.003)
                po, pcl = self.px[self.ds[i - 1]][0], closes[-1]
                self.tech[x] = {"pc": pc, "sig": sig,
                                "trend_up": 1.0 if pc > e20 > e50 else 0.0, "trend_dn": 1.0 if pc < e20 < e50 else 0.0,
                                "ret1": max(-4, min(4, math.log(pc / closes[-2]) / sig)),
                                "ret5": max(-4, min(4, math.log(pc / closes[-6]) / sig)),
                                "rsi": (100 - 100 / (1 + gain / max(loss, 1e-12)) - 50) / 50,
                                "below_hh20": max(-6, min(6, math.log(max(highs[-20:]) / pc) / sig)),
                                "above_ll20": max(-6, min(6, math.log(pc / min(lows[-20:])) / sig)),
                                "prev_oc": max(-4, min(4, math.log(pcl / po) / sig)) if po else 0.0}
            if closes:
                dl = c - closes[-1]
                gain = max(dl, 0) if gain is None else gain + (max(dl, 0) - gain) / 14
                loss = max(-dl, 0) if loss is None else loss + (max(-dl, 0) - loss) / 14
            e20 = c if e20 is None else e20 + 2 / 21 * (c - e20)
            e50 = c if e50 is None else e50 + 2 / 51 * (c - e50)
            closes.append(c); highs.append(h); lows.append(lo)


class Globals:
    def __init__(self):
        g = json.loads((FF / "globals.json").read_text())
        self.s = {k: (sorted(v), v) for k, v in g.items()}

    def ret(self, k, d):
        """Last close strictly before day d vs the one before it (us10y: change in points / 10)."""
        ds, v = self.s[k]
        i = bisect.bisect_left(ds, d) - 1
        if i < 1:
            return 0.0
        a, b = v[ds[i - 1]], v[ds[i]]
        if k == "us10y":
            return (b - a) / 10
        return math.log(b / a) if a and b else 0.0


class Fund:
    LAG = 75

    def __init__(self):
        from datetime import date, timedelta
        raw = json.loads((FF / "fund.json").read_text())
        self.by = {}
        for t, r in raw.items():
            ni, eq, sh = r.get("annualNetIncome", {}), r.get("annualStockholdersEquity", {}), r.get("annualOrdinarySharesNumber", {})
            rows = []
            for fy in sorted(ni):
                avail = (date.fromisoformat(fy) + timedelta(days=self.LAG)).isoformat()
                prev = [x for x in sorted(ni) if x < fy]
                rows.append((avail, ni[fy], eq.get(fy), sh.get(fy) or (sh[max(sh)] if sh else None),
                             ni[prev[-1]] if prev else None))
            self.by[t] = rows

    def at(self, t, d, pc):
        best = None
        for row in self.by.get(t, []):
            if row[0] <= d:
                best = row
        if not best or not best[3] or not pc:
            return None
        _, ni, eq, sh, ni_prev = best
        mcap = pc * sh
        return {"ey": max(-0.3, min(0.3, ni / mcap)), "bp": max(0.0, min(5.0, (eq or 0) / mcap)),
                "roe": max(-1.0, min(1.0, ni / eq)) if eq else 0.0,
                "growth": max(-2.0, min(2.0, ni / ni_prev - 1)) if ni_prev and ni_prev > 0 else 0.0,
                "log_mcap": math.log(mcap / 1e9)}


class Sat:
    def __init__(self):
        d = json.loads((ROOT / "cache" / "oil_flows.json").read_text())
        self.s = {k: (sorted(d[k]), d[k]) for k in ("india_imports", "gulf_inside")}

    def z(self, k, d):
        from datetime import date, timedelta
        cut = (date.fromisoformat(d) - timedelta(days=5)).isoformat()
        ds, v = self.s[k]
        i = bisect.bisect_right(ds, cut)
        if i < 35:
            return None
        a = st.mean(v[x] or 0 for x in ds[i - 7:i])
        b = st.mean(v[x] or 0 for x in ds[i - 35:i - 7])
        return max(-1.0, min(1.0, a / b - 1)) if b else 0.0


def build():
    """day -> (tickers, X0 [n x D] at an unchanged open, dX [n x D] per unit of gap (sigmas), meta)."""
    news, ctx, cache_of = load_news()
    G, FU, SA = Globals(), Fund(), Sat()
    pxs = {}
    out = {}
    tickers = sorted(t for t in STOCK_BY_TICKER if not intraday_block(t))
    for d in sorted(cache_of):
        cache = cache_of[d]
        c = ctx.get(d, {"vix_pct": 0.5, "nifty_tr5": 0.0, "nifty_tr20": 0.0})
        gl = {k: G.ret(k, d) for k in GKEYS}
        sat = {k: SA.z(k, d) for k in ("india_imports", "gulf_inside")}
        rows, meta = [], []
        for t in tickers:
            key = (cache, t)
            if key not in pxs:
                pxs[key] = Px(cache, t)
            p = pxs[key]
            tc = p.tech.get(d)
            if tc is None or d not in p.px or intraday_block(t, tc["pc"]):
                continue
            o, h, lo, cl = p.px[d][:4]
            if not o or not cl:
                continue
            sec = STOCK_BY_TICKER[t].sector
            x = np.zeros(len(ORDER))
            dx = np.zeros(len(ORDER))
            nr = news.get((d, t))
            s = 0.0
            if nr is not None and f(nr["net"]) != 0:
                s = 1.0 if f(nr["net"]) > 0 else -1.0
                jm = nr["jev_moves"]
                base = {"vix_pct": c["vix_pct"], "nifty_tr5": c["nifty_tr5"], "nifty_tr20": c["nifty_tr20"],
                        "abs_net": abs(f(nr["net"])), "vel": f(nr["velocity"]), "jev": f(jm),
                        "jev_missing": 0.0 if jm not in ("", None) else 1.0, "sig": f(nr["sigma_d"], 0.02),
                        "age": f(nr["lead_age_h"]), "log_ev": math.log1p(max(0, f(nr["n_events"]))),
                        "log_pub": math.log1p(max(0, f(nr["publishers"]))), "lint": f(nr["lead_int"])}
                x[IDX["has_news"]] = 1.0
                # move since the news up to yesterday's close, in sigmas, stock-up positive
                x[IDX["strict_pre"]] = max(-5, min(5, s * (f(nr["pre_sig"]) - f(nr["gap_sig"]))))
                for k, v in base.items():
                    x[IDX[f"s*{k}"]] = s * v
                x[IDX[f"s*sec:{sec}"]] = s
                drv = nr["lead_driver"]
                if f"s*drv:{drv}" in IDX:
                    x[IDX[f"s*drv:{drv}"]] = s
            for k in GKEYS:
                x[IDX[f"g:{k}"]] = gl[k]
            x[IDX["vix_pct"]], x[IDX["nifty_tr5"]], x[IDX["nifty_tr20"]] = c["vix_pct"], c["nifty_tr5"], c["nifty_tr20"]
            x[IDX["sig*spx"]] = tc["sig"] * 100 * gl["spx"]
            for k in ("spx", "brent", "usdinr"):
                x[IDX[f"sec:{sec}*{k}"]] = gl[k]
            for k in ("trend_up", "trend_dn", "ret1", "ret5", "rsi", "below_hh20", "above_ll20", "prev_oc"):
                x[IDX[k]] = tc[k]
            x[IDX["sigma"]] = tc["sig"] * 100
            x[IDX["s*trend_up"]], x[IDX["s*trend_dn"]], x[IDX["s*ret5"]] = s * tc["trend_up"], s * tc["trend_dn"], s * tc["ret5"]
            fu = FU.at(t, d, tc["pc"])
            if fu:
                x[IDX["has_fund"]] = 1.0
                for k, v in fu.items():
                    x[IDX[k]] = v
                    x[IDX[f"s*{k}"]] = s * v
            if sat["india_imports"] is not None:
                x[IDX["has_sat"]] = 1.0
                x[IDX["sat_imports"]], x[IDX["sat_gulf"]] = sat["india_imports"], sat["gulf_inside"] or 0.0
                x[IDX[f"sec:{sec}*sat_imports"]] = sat["india_imports"]
                x[IDX[f"sec:{sec}*sat_gulf"]] = sat["gulf_inside"] or 0.0
            # the open enters linearly: column value = gap (sigmas) x partner
            partners = [1.0, x[IDX["has_news"]], s, c["vix_pct"], tc["trend_up"], tc["trend_dn"]]
            for j, pv in zip(GAP_COLS, partners):
                dx[j] = pv
            g_act = max(-GCLIP, min(GCLIP, math.log(o / tc["pc"]) / tc["sig"]))
            rows.append((x, dx))
            meta.append({"t": t, "pc": tc["pc"], "sig": tc["sig"], "o": o, "h": h, "l": lo, "c": cl, "g": g_act,
                         "r_oc": cl / o - 1, "s": s})
        if rows:
            out[d] = (np.array([r[0] for r in rows]), np.array([r[1] for r in rows]), meta)
    return out, cache_of


# ───────────────────────── walk-forward model + orders ─────────────────────────

def walk(data, groups, first=R.FIRST, alpha=LL.ALPHA, k=K, sides=(1, -1)):
    """day -> orders [{t, side, lim (price, 0 = any open), p0}] from a model refitted monthly on earlier days."""
    use = [IDX[c] for g in ("G",) + tuple(groups) for c in COLS[g]]
    s = LL.Sums(len(use))
    model, cur, out = None, None, {}
    for d in sorted(data):
        X0, dX, meta = data[d]
        X0u, dXu = X0[:, use], dX[:, use]
        if d[:7] != cur:
            cur = d[:7]
            model = s.fit(alpha) if s.n > 2000 else None
        if model is not None and d[:7] >= first:
            a = model.predict(X0u)                       # expected open->close at an unchanged open
            kk = (dXu / model.sd) @ model.w             # per sigma of opening gap
            opts = []
            for i, m in enumerate(meta):
                best = None
                for side in sides:
                    p0 = side * a[i] - COST
                    slope = side * kk[i]               # d(profit)/d(gap)
                    gmin, gmax = -GCLIP, GCLIP
                    if side > 0:   # BUY LIMIT: fills if open <= limit -> profit must hold for every lower open
                        if slope < 0:
                            gs = (COST - a[i]) / kk[i] if kk[i] else -np.inf   # profit(g)=0
                            if gs <= gmin:
                                continue
                            lim_g = min(gs, gmax)
                        else:
                            if side * (a[i] + kk[i] * gmin) - COST <= 0:
                                continue
                            lim_g = gmax
                    else:          # SELL LIMIT: fills if open >= limit -> profit must hold for every higher open
                        if slope > 0:
                            gs = (-COST - a[i]) / kk[i] if kk[i] else np.inf
                            if gs >= gmax:
                                continue
                            lim_g = max(gs, gmin)
                        else:
                            if -(a[i] + kk[i] * gmax) - COST <= 0:
                                continue
                            lim_g = gmin
                    if best is None or p0 > best[0]:
                        best = (p0, side, lim_g)
                if best:
                    opts.append((best[0], best[1], best[2], m))
            opts.sort(key=lambda z: -z[0])
            day = []
            for p0, side, lim_g, m in opts[:k]:
                lg = max(-0.08, min(0.08, lim_g * m["sig"]))
                if side > 0:
                    lim = 0.0 if lim_g >= GCLIP - 1e-9 or lg >= 0.08 else math.floor(m["pc"] * math.exp(lg) / 0.05 + 1e-9) * 0.05
                else:
                    lim = 0.0 if lim_g <= -GCLIP + 1e-9 or lg <= -0.08 else LL.tick_up(m["pc"] * math.exp(lg))
                day.append({"t": m["t"], "side": side, "lim": lim, "p0": p0, "m": m})
            out[d] = day
        # the day settles: learn every stock's open->close at its actual open
        y = np.clip(np.array([m["r_oc"] for m in meta]), -LL.CLIP, LL.CLIP)
        Xa = X0u + np.array([m["g"] for m in meta])[:, None] * dXu
        s.n += len(y); s.sx += Xa.sum(0); s.sxx += Xa.T @ Xa; s.sxy += Xa.T @ y; s.sy += float(y.sum())
    return out


# ───────────────────────── account simulation (long and short) ─────────────────────────

def sim(books, lev=2.0, month_cap=0.06, worse=0.0, shares=None, first=R.FIRST, last="9999", stop_k=2.5):
    """books: name -> day -> [{t, side, lim, m}] (m: pc, sig, o, h, l, c). Same account rules as live and as
    scripts/bt_live_split.py: buying power split across books, then across the book's orders placed; a limit
    that is not reached is no trade; SL-M at max(2.5 sigma, 1%) from the fill; exit 15:15; charges; per-book kill
    switch (fewer than 9 wins in its last 20 filled trades: paper only); account month stop."""
    shares = shares or {b: 1 / len(books) for b in books}
    eq = peak = 15000.0
    max_dd, months = 0.0, defaultdict(float)
    wins = {b: [] for b in books}
    m_cur, m_start, m_stop = None, eq, False
    trades = won = filled = placed = 0
    all_days = sorted({d for b in books.values() for d in b if first <= d[:7] <= last})
    for d in all_days:
        if d[:7] != m_cur:
            m_cur, m_start, m_stop = d[:7], eq, False
        pnl = 0.0
        for b, orders in books.items():
            day = orders.get(d, [])
            kill = len(wins[b]) >= 20 and sum(wins[b][-20:]) < 9
            for o in day:
                m, side = o["m"], o["side"]
                op, hi, lo, cl = m["o"], m["h"], m["l"], m["c"]
                placed += 1
                if o["lim"] and ((side < 0 and op < o["lim"] - 1e-9) or (side > 0 and op > o["lim"] + 1e-9)):
                    continue
                filled += 1
                sp = max(stop_k * m["sig"], 0.01)
                stop = op * (1 - side * sp)
                if (side < 0 and hi >= stop) or (side > 0 and lo <= stop):
                    ex = stop * (1 - side * (R.STOP_SLIP + worse))
                else:
                    ex = cl - side * (R.EXIT_1515 + worse) * op
                wins[b].append(side * (ex - op) / op > 0.00106)
                if kill or m_stop:
                    continue
                qty = int(eq * lev * 0.95 * shares[b] * o.get("w", 1.0) / len(day) // m["pc"])
                if qty < 1:
                    continue
                p = side * qty * (ex - op) - playbook.charges(qty * op)
                pnl += p
                trades += 1
                won += p > 0
        eq += pnl
        months[d[:7]] += pnl
        if month_cap is not None and eq < m_start * (1 - month_cap):
            m_stop = True
        peak = max(peak, eq)
        max_dd = max(max_dd, 1 - eq / peak)
    e, mret = 15000.0, {}
    for mo in sorted(months):
        mret[mo] = months[mo] / e
        e += months[mo]
    mv = list(mret.values())
    return {"end_rs": round(eq), "max_dd_pct": round(100 * max_dd, 1), "months_up": round(sum(x > 0 for x in mv) / len(mv), 2),
            "median_month_pct": round(100 * sorted(mv)[len(mv) // 2], 2), "worst_month_pct": round(100 * min(mv), 1),
            "trades": trades, "win_rate": round(won / max(1, trades), 3), "fill_rate": round(filled / max(1, placed), 2),
            "by_year_pct": {y: round(100 * (math.prod(1 + v for mo, v in mret.items() if mo[:4] == y) - 1), 1)
                            for y in sorted({mo[:4] for mo in mret})}}


def as_ff(book, days_px):
    """Convert a bt_live_split book (shorts, limit as log gap) to sim()'s order format."""
    out = {}
    for d, orders in book.items():
        day = []
        for o in orders:
            c = o["c"]
            px = R.prices(days_px[d], c["t"])
            ds = sorted(px)
            if d not in px or ds.index(d) == 0:
                continue
            pc = px[ds[ds.index(d) - 1]][3]
            op, hi, lo, cl = px[d][:4]
            sig = SIG.get((d, c["t"]), 0.02)
            lim = 0.0 if o["g"] <= LL.GRID[0] + 1e-9 else LL.tick_up(pc * math.exp(o["g"]))
            day.append({"t": c["t"], "side": -1, "lim": lim, "m": {"pc": pc, "sig": sig, "o": op, "h": hi, "l": lo, "c": cl}})
        out[d] = day
    return out


SIG: dict = {}


def fmt(r):
    return (f"end {r['end_rs']:>6} dd {r['max_dd_pct']:>5} up {r['months_up']} med {r['median_month_pct']:>5} "
            f"worst {r['worst_month_pct']:>6} trades {r['trades']:>4} win {r['win_rate']} fill {r['fill_rate']} {r['by_year_pct']}")


def main():
    days, sigma, cache_of_l, sectors = L.load()
    SIG.update(sigma)
    rule = as_ff(SP.rule_book(days), cache_of_l)
    learner = as_ff(R.replay(days, sectors), cache_of_l)
    res = {}

    def run(name, books, **kw):
        for worse in (0.0, 0.001):
            r = sim(books, worse=worse, **kw)
            res[f"{name} | worse {worse}"] = r
            print(f"{name:44s} worse {worse:<5} {fmt(r)}", flush=True)

    run("LIVE: rule + news model (50/50)", {"rule": rule, "learner": learner})
    print("building the full feed (every stock, every day) ...", flush=True)
    data, _ = build()
    print(f"{len(data)} days, {sum(len(v[2]) for v in data.values())} stock-days, {len(ORDER)} inputs", flush=True)
    variants = [("news only (N), long+short, all stocks", ("N",)), ("N + market/global (M)", ("N", "M")),
                ("N + M + technicals (T)", ("N", "M", "T")), ("N + M + T + fundamentals (F)", ("N", "M", "T", "F")),
                ("FULL FEED: N + M + T + F + satellite (S)", ("N", "M", "T", "F", "S"))]
    books = {}
    for name, groups in variants:
        books[name] = walk(data, groups)
        run(name, {"ff": books[name]})
    full = books[variants[-1][0]]
    run("rule + FULL FEED (50/50)", {"rule": rule, "ff": full})
    run("rule + news model + FULL FEED (thirds)", {"rule": rule, "learner": learner, "ff": full})
    sides = defaultdict(int)
    for d, o in full.items():
        for x in o:
            sides[x["side"]] += 1
    print("full-feed orders by side:", dict(sides), flush=True)
    (ROOT / "reports" / "bt_fullfeed.json").write_text(json.dumps({"inputs": len(ORDER), "groups": {g: len(c) for g, c in COLS.items()},
                                                                   "runs": res, "orders_by_side": dict(sides)}, indent=1))


if __name__ == "__main__":
    main()
