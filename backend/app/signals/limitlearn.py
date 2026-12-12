"""SELL 1D by the self-learning limit-order model (scripts/bt_limit.py).

What it does each morning: every SELL 1D call that passed the hard checks (Jev coverage, intraday-allowed
stock, not satellite-driven) gets a predicted after-cost short result from a ridge model of what is known
before the open. The model also says how high the stock must OPEN for the short to be worth it: that is
the SELL LIMIT price for NSE's pre-open order window (09:00-09:07). The order fills at the official open only
if the stock opens at or above it. The 5 calls with the best prediction (at an unchanged open) are the day's
orders; a day where none qualifies has no SELL 1D trade.

How it learns: the model is a ridge regression kept as running sums (n, sum x, sum xx', sum xy), so adding a
finished day is cheap and nothing but the sums is stored. It starts from every SELL 1D call of
Jan 2022 - Dec 2026 (data/limit_model.json, scripts/train_limit_model.py) and, at the start of every month,
adds every call FIOS recorded and settled since (app.signals.pool). Each month trades on a model that has
never seen that month, exactly as tested.

Tested walk-forward (bt_limit.py): +0.08% a day in 2023, +0.10% in 2024-25, +0.10% in Dec 2025-Dec 2026;
Rs15k at 3x, one account Jan 2023 -> Dec 2026: Rs58,859 (max fall 52%). Today's fixed rule on the same days:
Rs33,108. Fragile to costs: exits 0.1% worse than measured lose money.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from app.signals.universe import STOCK_BY_TICKER

DATA = Path(__file__).parent / "data" / "limit_model.json"
COST = 0.00136
CLIP = 0.05
ALPHA = 30.0
K = 5
GRID = np.arange(-0.08, 0.0801, 0.0005)  # log(open / previous close)
PRE_CLIP = 5.0
DRIVERS = ["middle_east", "crude_oil", "pandemic", "russia_ukraine", "india_disaster", "natural_gas", "india_china",
           "global_risk", "rbi_rates", "india_politics", "monsoon", "china_stimulus"]
BASE = ["vix_pct", "nifty_tr5", "nifty_tr20", "abs_net", "velocity", "jev_moves", "jev_missing", "sigma", "pre_sig",
        "lead_age_h", "log_events", "log_publishers", "lead_int"]
PRE_IDX = BASE.index("pre_sig")


def _f(x, d=0.0) -> float:
    try:
        v = float(x)
        return v if math.isfinite(v) else d
    except (TypeError, ValueError):
        return d


def vector(r: dict, sectors: list[str]) -> list[float]:
    """r: raw fields (see BASE; 'pre' is the move since the news in sigmas, our way positive, up to the
    open when known; 'sector', 'driver'). Same function for training and live."""
    jm = r.get("jev")
    v = [_f(r.get("vix_pct"), 0.5), _f(r.get("nifty_tr5")), _f(r.get("nifty_tr20")), abs(_f(r.get("net"))),
         _f(r.get("vel")), _f(jm), 0.0 if jm not in (None, "") else 1.0, _f(r.get("sig"), 0.02),
         max(-PRE_CLIP, min(PRE_CLIP, _f(r.get("pre")))), _f(r.get("age")), math.log1p(max(0.0, _f(r.get("nev")))),
         math.log1p(max(0.0, _f(r.get("pub")))), _f(r.get("lint"))]
    v += [1.0 if r.get("sector") == s else 0.0 for s in sectors]
    v += [1.0 if r.get("driver") == d else 0.0 for d in DRIVERS]
    return v


def target(r_oc: float) -> float:
    return max(-CLIP, min(CLIP, -r_oc - COST))


class Sums:
    """Running sums for a ridge regression on standardized features (matches sklearn Ridge(alpha) fitted
    on (X - mean) / std with an intercept)."""

    def __init__(self, dim: int):
        self.n = 0
        self.sx = np.zeros(dim)
        self.sxx = np.zeros((dim, dim))
        self.sxy = np.zeros(dim)
        self.sy = 0.0

    def add(self, x, y: float) -> None:
        x = np.asarray(x, float)
        self.n += 1
        self.sx += x
        self.sxx += np.outer(x, x)
        self.sxy += x * y
        self.sy += y

    def to_json(self) -> dict:
        return {"n": self.n, "sx": self.sx.tolist(), "sxx": self.sxx.tolist(), "sxy": self.sxy.tolist(), "sy": self.sy}

    @classmethod
    def from_json(cls, d: dict) -> Sums:
        s = cls(len(d["sx"]))
        s.n, s.sy = d["n"], d["sy"]
        s.sx, s.sxx, s.sxy = np.array(d["sx"]), np.array(d["sxx"]), np.array(d["sxy"])
        return s

    def copy(self) -> Sums:
        return Sums.from_json(self.to_json())

    def fit(self, alpha: float = ALPHA) -> Model:
        n = self.n
        mu = self.sx / n
        var = np.diag(self.sxx) / n - mu ** 2
        sd = np.sqrt(np.maximum(var, 0)) + 1e-9
        cov = self.sxx - n * np.outer(mu, mu)
        a = cov / np.outer(sd, sd) + alpha * np.eye(len(mu))
        b = (self.sxy - n * mu * (self.sy / n)) / sd
        w = np.linalg.solve(a, b)
        return Model(mu, sd, w, self.sy / n, n)


class Model:
    def __init__(self, mu, sd, w, b0, n):
        self.mu, self.sd, self.w, self.b0, self.n = mu, sd, w, b0, n

    def predict(self, X) -> np.ndarray:
        X = np.atleast_2d(np.asarray(X, float))
        return self.b0 + ((X - self.mu) / self.sd) @ self.w


def limit_gap(model: Model, x: list[float], pre_close: float, sig: float) -> tuple[float, float | None]:
    """(prediction at an unchanged open, lowest log(open/prev close) at which the short is expected to pay
    after costs, or None). The opening move enters only through pre_sig: a short's pre_sig falls by
    gap / sigma as the open rises."""
    base = np.asarray(x, float)
    M = np.repeat(base[None, :], len(GRID), 0)
    M[:, PRE_IDX] = np.clip(pre_close - GRID / max(sig, 0.003), -PRE_CLIP, PRE_CLIP)
    p = model.predict(M)
    p0 = float(model.predict(base)[0])
    ok = np.where(p > 0)[0]
    if not len(ok) or not np.all(p[ok[0]:] > 0):
        return p0, None
    return p0, float(GRID[ok[0]])


def tick_up(px: float, tick: float = 0.05) -> float:
    """Round a SELL limit up to the exchange tick (never fill below the break-even open)."""
    return round(math.ceil(px / tick - 1e-9) * tick, 2)


_base: dict = {}


def shipped() -> dict:
    if not _base:
        _base.update(json.loads(DATA.read_text()))
    return _base


def sector_of(ticker: str) -> str:
    st = STOCK_BY_TICKER.get(ticker)
    return st.sector if st else "?"


def model_from(extra_rows: list[tuple[dict, float]]) -> tuple[Model, dict]:
    """Shipped sums + live settled calls (raw fields, after-cost short result). Returns (model, info)."""
    d = shipped()
    s = Sums.from_json(d["sums"])
    for raw, r_oc in extra_rows:
        s.add(vector(raw, d["sectors"]), target(r_oc))
    return s.fit(d.get("alpha", ALPHA)), {"trained_through": d["trained_through"], "shipped_calls": d["sums"]["n"],
                                          "live_calls": len(extra_rows), "calls": s.n}


HOW = ("SELL 1D picks come from a model that learns from every SELL call FIOS has made since 2022 and retrains "
       "on the 1st of each month with the calls it recorded since. Each pick has a SELL LIMIT price: the lowest "
       "open at which it expects the short to pay after costs.")
ORDER_HOW = ("Place MIS (intraday) SELL LIMIT orders at the limit prices below in the 09:00-09:07 pre-open window. "
             "Each fills at the official open only if the stock opens at or above its limit; if it does not fill, "
             "there is no trade in that stock (that is the point). After a fill, place the SL-M stop at the shown % "
             "above your fill price; square off by 15:15.")


def choose(rows: list[dict], model: Model, info: dict, k: int = K) -> None:
    """Decide the day's SELL 1D trades in place: the model replaces the fixed SELL 1D filters and ranking.
    Hard blocks (no Jev, stock not allowed intraday, satellite-driven) still stop a call. BUY and 5-day
    calls are untouched."""
    sectors = shipped()["sectors"]
    cands = []
    for r in rows:
        if r.get("horizon_days") != 1 or "SELL" not in r.get("action", "") or r.get("learn") is None:
            continue
        r["open_condition"] = None  # the limit price is the opening condition
        if r.get("hard_blocked_by"):
            r["tradable"], r["blocked_by"] = False, list(r["hard_blocked_by"])
            continue
        raw = r["learn"]
        p0, g = limit_gap(model, vector(raw, sectors), _f(raw.get("pre")), _f(raw.get("sig"), 0.02))
        r["learner"] = {"pred_pct": round(p0 * 100, 3), "limit_gap_pct": round(g * 100, 2) if g is not None else None}
        if g is None or not raw.get("pc"):
            r["tradable"] = False
            r["blocked_by"] = ["learner: expects a loss after costs at any opening price"]
            continue
        cands.append((p0, g, r))
    cands.sort(key=lambda t: -t[0])
    for i, (p0, g, r) in enumerate(cands):
        r["rank"] = {"by": "learner", "position": i + 1, "of": len(cands), "top": k, "value": round(p0 * 100, 3)}
        if i >= k:
            r["tradable"] = False
            r["blocked_by"] = [f"learner ranked #{i + 1} (only its top {k} a day are traded)"]
            continue
        pc = float(r["learn"]["pc"])
        any_open = g <= GRID[0] + 1e-9
        r["tradable"], r["blocked_by"] = True, []
        r["grade"] = "paper"
        r["limit"] = {"price": tick_up(pc * math.exp(g)), "gap_pct": round((math.exp(g) - 1) * 100, 2),
                      "any_open": bool(any_open), "prev_close": round(pc, 2),
                      "text": ("fills at any opening price" if any_open else
                               f"fills only if it opens at or above ₹{tick_up(pc * math.exp(g)):,.2f} "
                               f"({(math.exp(g) - 1) * 100:+.2f}% on yesterday's close)")}
