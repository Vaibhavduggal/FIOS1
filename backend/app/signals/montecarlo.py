"""
Monte Carlo trade ideas: turn live event signals into buy / sell / hold calls with odds.

For each stock:
  1. History  - 2 years of daily closes from Yahoo -> log returns.
  2. Volatility - EWMA (RiskMetrics, lambda 0.94) blended with long-run vol; it keeps
     updating inside every simulated path, so calm/stormy regimes persist (vol clustering).
  3. Shocks - filtered historical simulation: past returns divided by the vol at the time
     give standardised shocks; we resample those, so fat tails and crash days from the
     stock's own history are kept (no normal-distribution assumption).
  4. Drift - long-run mean shrunk 80% to zero, plus the event tilt from FIOS's live
     signals: tanh(net signal score) x 0.6 daily sigma (blended with the beta-implied move when
     today's driver move is known), minus whatever the stock has already moved since the
     event ("priced in"), released over the next days with a 1.5-day half-life.
  5. Paths - thousands of price paths over the horizon -> probability of a gain, expected
     return, 5-95% range, value-at-risk, and a trade plan (target 1.5 sigma, disaster stop 2.5 sigma)
     scored path by path on whichever level is hit first.

The edge comes from the signals; the simulation turns it into odds and a risk range.
Signals are model output from news, not advice.
"""

from __future__ import annotations

import hashlib
import math
import time

import numpy as np

from app.signals import market
from app.signals.universe import INDEX_BY_SYMBOL, STOCK_BY_TICKER

LAMBDA = 0.94
EVENT_HALF_LIFE_D = 1.5
TILT_SIGMAS = 0.6
_hist_cache: dict[str, tuple[float, np.ndarray]] = {}


def track_record() -> dict:
    """Year-long walk-forward record per call type, from data/rules.json (test = unseen last third)."""
    from app.signals import rules

    cfg = rules.config()
    if cfg.get("calls"):
        calls = {}
        for k, v in cfg["calls"].items():
            t = v.get("test") or {}
            calls[k] = {"n": t.get("n", 0), "hit": t.get("hit", 0), "avg_pct": t.get("avg_pct", 0),
                        "t": t.get("t_day"), "days_positive": t.get("days_pos"),
                        "verdict": {"proven": "reliable", "paper": "paper"}.get(rules.grade(v), "unproven"),
                        "rule": v.get("rule"),
                        "rank": v.get("rank"),
                        "all_calls": v.get("test_all")}
        days = cfg.get("test", [None, None])
        return {"period": days, "trading_days": None, "stock_days": None, "full_period": cfg.get("period"),
                "benchmark": "Nifty 50, from the open, after costs", "variant": cfg.get("variant"),
                "calls": calls, "note": cfg.get("note")}
    return {}


def track_for(action: str, horizon: int) -> dict | None:
    """Backtested record of this kind of call (BUY/SELL at 1D or 5D), if measured."""
    if action == "HOLD":
        return None
    side = "SELL" if "SELL" in action else "BUY"
    key = f"{side} {'1D' if horizon <= 2 else '5D' if horizon <= 10 else ''}".strip()
    rec = track_record().get("calls", {}).get(key)
    if not rec:
        return {"verdict": "untested", "label": f"{side} {horizon}D"}
    rk = rec.get("rank")
    label = f"{key} (top {rk['top']} a day by news {rk['by']})" if rk else key
    return {"label": label, **{k: rec.get(k) for k in ("n", "hit", "avg_pct", "verdict", "days_positive", "all_calls")}}


async def closes(symbol: str) -> np.ndarray | None:
    hit = _hist_cache.get(symbol)
    if hit and time.time() - hit[0] < 6 * 3600:
        return hit[1]
    async with market._client() as client:
        res = await market._chart(client, symbol, "2y", "1d", 12 * 3600)
    if not res:
        return None
    px = np.array([c for _, c in market._series(res) if c and c > 0], dtype=float)
    if len(px) < 120:
        return None
    _hist_cache[symbol] = (time.time(), px)
    return px


def _ewma_vol(r: np.ndarray) -> tuple[np.ndarray, float]:
    """Conditional vol before each return, and the vol for tomorrow."""
    var = np.empty(len(r))
    v = float(np.var(r[:30])) or 1e-4
    for i, x in enumerate(r):
        var[i] = v
        v = LAMBDA * v + (1 - LAMBDA) * x * x
    return np.sqrt(var), math.sqrt(v)


def _event_drift(sig: dict | None, sigma_d: float) -> tuple[float, list[str]]:
    """Total expected event move (log-return) still to come, with an explanation."""
    if not sig or not sig.get("net"):
        return 0.0, ["No live event signal: drift is ~0, the simulation shows pure risk."]
    net = float(sig["net"])
    # saturating: many stacked stories can't push the tilt past ~0.6 daily sigma
    strength = math.tanh(net / (2.0 if sig.get("is_index") else 1.0))
    conf = float(sig.get("confidence") or 0.6)
    move = strength * TILT_SIGMAS * sigma_d * (0.5 + 0.5 * conf)
    why = [f"Signal score {net:+.2f} (confidence {conf:.0%}) -> event tilt {move*100:+.2f}% over the next days"]
    imp = sig.get("implied_move_pct")
    if imp is not None and imp * net > 0:
        move = 0.5 * move + 0.5 * imp / 100
        why.append(f"blended with beta-implied move today {imp:+.2f}%")
    if sig.get("conflicted"):
        move *= 0.5
        why.append("conflicting events: tilt halved")
    done = sig.get("reaction_pct")
    if done is not None and done * move > 0:
        left = max(0.0, abs(move) - abs(done) / 100) * (1 if move > 0 else -1)
        why.append(f"already moved {done:+.2f}% since the news -> {left*100:+.2f}% left to price in")
        move = left
    return move, why


def simulate_paths(px: np.ndarray, horizon: int, paths: int, event_move: float, seed: int,
                   vol_boost: float = 1.0) -> dict:
    r = np.diff(np.log(px))
    cond, sig_next = _ewma_vol(r)
    z = r / np.where(cond > 0, cond, 1e-4)
    z = (z - z.mean()) / (z.std() or 1)
    lr_vol = float(r.std())
    sigma0 = math.sqrt(0.7 * sig_next**2 + 0.3 * lr_vol**2) * vol_boost
    mu_base = 0.2 * float(r.mean())

    # event move released with a half-life: fraction realised by day d
    days = np.arange(1, horizon + 1)
    cum = 1 - 0.5 ** (days / EVENT_HALF_LIFE_D)
    ev_daily = np.diff(np.concatenate([[0.0], cum])) * event_move

    rng = np.random.default_rng(seed)
    shocks = z[rng.integers(0, len(z), size=(paths, horizon))]
    var = np.full(paths, sigma0**2)
    logp = np.zeros((paths, horizon))
    acc = np.zeros(paths)
    for d in range(horizon):
        s = np.sqrt(var)
        step = mu_base + ev_daily[d] - 0.5 * var + s * shocks[:, d]
        acc += step
        logp[:, d] = acc
        var = LAMBDA * var + (1 - LAMBDA) * step**2
    return {"logp": logp, "sigma_d": sigma0, "lr_vol": lr_vol, "ev_daily": ev_daily}


def _trade(logp: np.ndarray, side: int, tgt: float, stp: float) -> dict:
    """First-touch outcome per path for a long (side=1) or short (side=-1) trade."""
    ret = np.expm1(logp) * side
    hit_t = ret >= tgt
    hit_s = ret <= -stp
    first_t = np.where(hit_t.any(1), hit_t.argmax(1), 10**6)
    first_s = np.where(hit_s.any(1), hit_s.argmax(1), 10**6)
    out = np.where(first_t < first_s, tgt, np.where(first_s < first_t, -stp, ret[:, -1]))
    return {"p_target": float((first_t < first_s).mean()), "p_stop": float((first_s < first_t).mean()),
            "expectancy_pct": float(out.mean() * 100), "win_rate": float((out > 0).mean())}


def _plan_stats(logp: np.ndarray, side: int, stp: float, var_step: float, cost_pct: float) -> dict:
    """Odds for the plan the trader actually follows: enter now, disaster stop at stp, no take-profit,
    exit at the end of the horizon. Simulated paths are daily steps, so a stop touched INSIDE a day and
    then recovered would be missed (a 1-day trade has only one step): the chance of touching the stop
    within each step is added with the Brownian-bridge formula. Audit (scripts/audit_models.py): the
    real chance of touching a 2.5-sigma stop intraday is ~2.2x the chance of closing beyond it."""
    b = math.log(1 + stp)
    adverse = -side * logp  # cumulative adverse log move per path and step
    start = np.concatenate([np.zeros((len(adverse), 1)), adverse[:, :-1]], axis=1)
    gap_a, gap_b = np.maximum(b - start, 0), np.maximum(b - adverse, 0)
    p_step = np.where((gap_a <= 0) | (gap_b <= 0), 1.0, np.exp(-2 * gap_a * gap_b / max(var_step, 1e-8)))
    p_touch = 1 - np.prod(1 - p_step, axis=1)
    final = side * np.expm1(logp[:, -1])
    out = p_touch * -stp + (1 - p_touch) * final
    return {"p_stop": float(p_touch.mean()), "expectancy_pct": float(out.mean() * 100 - cost_pct),
            "win_rate": float(((1 - p_touch) * (final > cost_pct / 100)).mean())}


# Display calibration of the chance of a gain over 1 day (scripts/audit_models.py on the year's 15,162
# signal days): bearish odds were accurate (SELL calls: model 57.1% down, actual 57.4%), bullish odds
# were too high (model 52-56% up -> actual 47-49%). The call logic keeps the raw model value (as tested).
_P_UP_MODEL = [0.20, 0.377, 0.439, 0.481, 0.516, 0.558, 0.607, 0.80]
_P_UP_ACTUAL = [0.18, 0.338, 0.436, 0.471, 0.471, 0.488, 0.512, 0.60]
# Multi-day 5-95% ranges held the real move 87% of the time; widened 8% they hold ~90% (1-day ranges,
# used for the open->close trade, were already right: 90.2% / 50.1%).
RANGE_SCALE = 1.08
COST_PCT = 0.136  # Indian intraday round trip incl. exit slippage (see ledger.COST_PCT)


def calibrated_p_up(p: float, horizon: int) -> float:
    return float(np.interp(p, _P_UP_MODEL, _P_UP_ACTUAL)) if horizon <= 2 else p


def _widen(final: np.ndarray, horizon: int) -> np.ndarray:
    if horizon < 2:
        return final
    m = float(np.median(final))
    return m + RANGE_SCALE * (final - m)


MIN_NET = 0.3  # backtest (30 days, 2,776 stock-days): signals weaker than this had no edge (50.2% hit)


STOP_SIGMA = 2.5


def decide(p_up: float, exp_ret: float, sig: dict | None, long_trade: dict, short_trade: dict) -> tuple[str, str]:
    if sig and sig.get("net") is not None and abs(float(sig["net"])) < MIN_NET:
        return "HOLD", "Signal too weak to trade: in the backtest, signals this weak were a coin-flip"
    bias = (sig or {}).get("bias")
    conflicted = (sig or {}).get("conflicted")
    if p_up >= 0.60 and exp_ret > 0 and long_trade["expectancy_pct"] > 0 and bias == "bullish" and not conflicted:
        return "STRONG BUY", "Signals bullish, >=60% of simulated paths finish higher, positive trade expectancy"
    if p_up >= 0.54 and exp_ret > 0 and long_trade["expectancy_pct"] > 0:
        return "BUY", "Odds tilted up with positive expectancy"
    if p_up <= 0.40 and exp_ret < 0 and short_trade["expectancy_pct"] > 0 and bias == "bearish" and not conflicted:
        return "STRONG SELL", "Signals bearish, >=60% of simulated paths finish lower: exit longs / short via F&O"
    if p_up <= 0.46 and exp_ret < 0 and short_trade["expectancy_pct"] > 0:
        return "SELL", "Odds tilted down: trim or avoid"
    return "HOLD", "No meaningful edge after volatility: odds near a coin-flip"


def evaluate(px: np.ndarray, sig: dict | None, horizon: int = 5, paths: int = 4000, seed: int = 0,
             spot: float | None = None) -> dict:
    """Pure Monte Carlo call for one price history (no network): used live and by the backtest."""
    horizon = max(1, min(int(horizon), 60))
    paths = max(500, min(int(paths), 20000))
    r = np.diff(np.log(px))
    _, sig_next = _ewma_vol(r)
    sigma_d = math.sqrt(0.7 * sig_next**2 + 0.3 * float(r.std()) ** 2)
    ev_move, why = _event_drift(sig, sigma_d)
    vol_boost = 1.15 if (sig or {}).get("conflicted") else 1.0
    sim = simulate_paths(px, horizon, paths, ev_move, seed, vol_boost)
    logp = sim["logp"]
    spot = float(spot or px[-1])
    final = np.expm1(logp[:, -1])
    sig_h = sim["sigma_d"] * math.sqrt(horizon)
    tgt, stp = max(1.5 * sig_h, 0.01), max(1.0 * sig_h, 0.007)  # the call logic (as backtested)
    long_t, short_t = _trade(logp, 1, tgt, stp), _trade(logp, -1, tgt, stp)
    # The stop shown to the trader is a wide disaster stop: in the small-account simulation
    # (scripts/trader_sim.py) a 1-sigma stop was hit by ordinary noise and lost money every way it was
    # tried; 2-2.5 sigma was best on the earlier months and held up on the unseen ones.
    plan_stp = max(STOP_SIGMA * sig_h, 0.01)
    p_up = float((final > 0).mean())
    exp_ret = float(final.mean())
    action, reason = decide(p_up, exp_ret, sig, long_t, short_t)
    side = -1 if "SELL" in action else 1
    shown = _widen(final, horizon)
    q = np.percentile(shown, [5, 25, 50, 75, 95])
    tail = shown[shown <= q[0]]
    plan_odds = _plan_stats(logp, side, plan_stp, sim["sigma_d"] ** 2, COST_PCT)
    plan_odds["p_target"] = float((np.expm1(logp) * side >= tgt).any(1).mean())  # reached the target at some close
    return {
        "price": round(spot, 2), "horizon_days": horizon, "paths": paths,
        "action": action, "reason": reason,
        "p_up": round(calibrated_p_up(p_up, horizon), 3), "p_up_model": round(p_up, 3),
        "expected_return_pct": round(exp_ret * 100, 2),
        "median_return_pct": round(float(q[2]) * 100, 2),
        "range_pct": {"p5": round(float(q[0]) * 100, 2), "p25": round(float(q[1]) * 100, 2),
                      "p75": round(float(q[3]) * 100, 2), "p95": round(float(q[4]) * 100, 2)},
        "var95_pct": round(-float(q[0]) * 100, 2),
        "cvar95_pct": round(-float(tail.mean()) * 100, 2) if len(tail) else None,
        "daily_vol_pct": round(sim["sigma_d"] * 100, 2),
        "event_move_pct": round(ev_move * 100, 2),
        "edge_sigma": round(exp_ret / sig_h, 3) if sig_h else 0,
        "plan": {
            "side": "long" if side > 0 else "short",
            "entry": round(spot, 2),
            "target": round(spot * (1 + side * tgt), 2), "stop": round(spot * (1 - side * plan_stp), 2),
            "target_pct": round(tgt * 100, 2), "stop_pct": round(plan_stp * 100, 2),
            "exit": "square off at the close (15:15-15:20) unless the disaster stop is hit",
            **{k: round(v, 3) for k, v in plan_odds.items()},
            "odds_basis": "this plan: disaster stop, no take-profit, exit at the close; intraday stop touches "
                          "included; expectancy and win rate after ~0.14% costs",
        },
        "why": why,
        "track": track_for(action, horizon),
        "_logp": logp,
    }


async def run(target: str, sig: dict | None, horizon: int = 5, paths: int = 4000,
              seed_key: str = "", detail: bool = False) -> dict | None:
    t = target.upper()
    st = STOCK_BY_TICKER.get(t)
    ix = INDEX_BY_SYMBOL.get(t)
    if not st and not ix:
        return None
    sym = st.yahoo if st else ix.yahoo
    px = await closes(sym)
    if px is None:
        return None
    seed = int(hashlib.sha1(f"{t}|{seed_key}|{horizon}".encode()).hexdigest()[:8], 16)
    res = evaluate(px, sig, horizon, paths, seed, spot=(sig or {}).get("price"))
    logp = res.pop("_logp")
    spot = res["price"]
    out = {
        "ticker": t, "name": st.name if st else ix.name, "sector": st.sector if st else "Index", **res,
        "signal": {k: (sig or {}).get(k) for k in ("net", "bias", "confidence", "conflicted", "implied_move_pct",
                                                    "reaction_pct")},
        "drivers": [e["label"] for e in (sig or {}).get("events", [])[:3]],
    }
    if detail:
        h = res["horizon_days"]
        paths_r = np.expm1(logp)
        if h >= 2:
            med = np.median(paths_r, axis=0)
            paths_r = med + RANGE_SCALE * (paths_r - med)
        fan = np.percentile(paths_r, [5, 25, 50, 75, 95], axis=0)
        out["fan"] = [{"day": d + 1, **{f"p{p}": round(spot * (1 + float(fan[i, d])), 2)
                                       for i, p in enumerate((5, 25, 50, 75, 95))}} for d in range(h)]
        final = np.expm1(logp[:, -1])
        hist, edges = np.histogram(final * 100, bins=40)
        out["histogram"] = [{"x": round(float((edges[i] + edges[i + 1]) / 2), 2), "n": int(c)} for i, c in enumerate(hist)]
        out["sample_paths"] = [[round(spot * (1 + float(v)), 2) for v in np.expm1(logp[i])] for i in range(min(30, len(logp)))]
        out["history"] = [round(float(v), 2) for v in px[-60:]]
    return out


async def ideas(board: list[dict], horizon: int = 5, limit: int = 25, seed_key: str = "") -> list[dict]:
    import asyncio

    rows = [b for b in board if b.get("ticker") in STOCK_BY_TICKER][:limit]
    res = await asyncio.gather(*[run(b["ticker"], b, horizon, 4000, seed_key) for b in rows],
                               return_exceptions=True)
    out = [r for r in res if isinstance(r, dict)]
    rank = {"STRONG BUY": 0, "STRONG SELL": 1, "BUY": 2, "SELL": 3, "HOLD": 4}
    out.sort(key=lambda r: (rank[r["action"]], -abs(r["edge_sigma"])))
    return out
