"""
Commodity forecast checker: was FIOS right about gold, crude, silver, gas and copper, why not when it
was wrong, and a self-correcting challenger that takes over only once it has proven itself.

Every trading-day evening the live outlook (next week = 5 trading days, next month = 20) is written down
with the inputs behind it. Once 5 / 20 trading days have passed, each forecast is scored on the real
futures close: right or wrong, by how much, and which inputs pointed the wrong way.

Self-correction, with a guard. The challenger is a small learner (ridge logistic regression on the same
inputs, recent results weighted most: half-life 60 forecasts) trained on last year's backtest rows plus
every settled live forecast, refitted daily. In the walk-forward test on that year it was NOT better than
the shipped outlook (scripts/bt_commod_check.py: re-weighting after every miss mostly chased noise), so it
runs in the shadow: its forecasts are recorded and scored the same way, and it replaces the shown forecast
for a commodity and horizon only when its own live record beats the shipped one on at least
PROMOTE_MIN settled forecasts (lower Brier score by PROMOTE_BRIER, and no lower hit rate).

Display only: nothing here reaches the stock signals. The outlook items that feed stocks
(outlook.signal_items) read the backtest-tested outlook, never the checker or the challenger.
"""

from __future__ import annotations

import asyncio
import csv
import json
import logging
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

logger = logging.getLogger("fios.signals.commodlearn")
IST = timezone(timedelta(hours=5, minutes=30))
PATH = "commod/track.json"
REPORTS = Path(__file__).resolve().parents[2] / "reports"
FEATS = ("news", "momentum", "macro", "physical")
HORIZONS = ("5", "20")
LAM, HALF = 20.0, 60.0  # challenger: ridge strength and half-life in forecasts (picked on the early months)
PROMOTE_MIN, PROMOTE_BRIER = 40, 0.005
LEAN = 0.10  # an input counts as pointing a way when |value| >= this
NAMES = {"news": "world news", "momentum": "price trend", "macro": "dollar / US yields", "physical": "satellite supply",
         "jev": "Jev"}

_seed: dict | None = None
_fits: dict[tuple, tuple[str, np.ndarray]] = {}
_lock = asyncio.Lock()


# ───────────────────────── inputs and the challenger ─────────────────────────

def xvec(feats: dict, jev_p: float | None) -> np.ndarray:
    return np.array([1.0] + [float(feats.get(k) or 0.0) for k in FEATS] +
                    [2 * (jev_p - 0.5) if jev_p is not None else 0.0])


def fit(X: np.ndarray, y: np.ndarray, w: np.ndarray, lam: float = LAM) -> np.ndarray:
    """Weighted ridge logistic regression (Newton steps)."""
    b = np.zeros(X.shape[1])
    for _ in range(25):
        p = 1 / (1 + np.exp(-X @ b))
        g = X.T @ (w * (p - y)) + lam * b
        H = (X.T * (w * p * (1 - p))) @ X + lam * np.eye(len(b))
        step = np.linalg.solve(H, g)
        b -= step
        if float(np.abs(step).max()) < 1e-6:
            break
    return b


def prob(b: np.ndarray, x: np.ndarray) -> float:
    return float(min(0.8, max(0.2, 1 / (1 + math.exp(-float(x @ b))))))


def seed_rows() -> dict:
    """Last year's backtest rows (reports/bt_commodity_rows.csv): {key: [(day, feats, jev{h}, ret{h})]}."""
    global _seed
    if _seed is not None:
        return _seed
    out: dict[str, list] = {}
    f = REPORTS / "bt_commodity_rows.csv"
    if f.exists():
        for r in csv.DictReader(f.open()):
            def num(k):
                try:
                    return float(r[k])
                except (KeyError, TypeError, ValueError):
                    return None
            out.setdefault(r["key"], []).append({
                "day": r["day"], "feats": {k: num(k) or 0.0 for k in FEATS},
                "jev": {"5": num("jev5"), "20": num("jev20")}, "ret": {"5": num("r5"), "20": num("r20")}})
        for v in out.values():
            v.sort(key=lambda r: r["day"])
    _seed = out
    return out


def training_rows(key: str, h: str, track: dict) -> list[dict]:
    """Rows with a known outcome, oldest first: backtest year, then settled live forecasts after it."""
    seed = [r for r in seed_rows().get(key, []) if r["ret"].get(h) is not None]
    last = seed[-1]["day"] if seed else ""
    live = [{"day": fc["day"], "feats": fc["feats"], "jev": fc.get("jev") or {}, "ret": {h: fc["settled"][h]["ret"]}}
            for fc in track.get("forecasts", [])
            if fc.get("key") == key and fc["day"] > last and (fc.get("settled") or {}).get(h)]
    return seed + sorted(live, key=lambda r: r["day"])


def challenger(key: str, h: str, track: dict, day: str) -> np.ndarray | None:
    """The challenger's weights for this commodity and horizon, refitted once a day."""
    hit = _fits.get((key, h))
    if hit and hit[0] == day:
        return hit[1]
    rows = training_rows(key, h, track)
    if len(rows) < 40:
        return None
    n = len(rows)
    X = np.array([xvec(r["feats"], r["jev"].get(h)) for r in rows])
    y = np.array([1.0 if r["ret"][h] > 0 else 0.0 for r in rows])
    w = np.array([0.5 ** ((n - 1 - i) / HALF) for i in range(n)])
    b = fit(X, y, w)
    _fits[(key, h)] = (day, b)
    return b


# ───────────────────────── scoring and explaining ─────────────────────────

def explain(fc: dict, h: str, ret: float) -> dict:
    """Which inputs pointed the right way and which the wrong way, in words."""
    up = ret > 0
    vals = {**{k: float(fc["feats"].get(k) or 0.0) for k in FEATS}}
    j = (fc.get("jev") or {}).get(h)
    if j is not None:
        vals["jev"] = 2 * (j - 0.5)
    right = [k for k, v in vals.items() if abs(v) >= LEAN and (v > 0) == up]
    wrong = [k for k, v in vals.items() if abs(v) >= LEAN and (v > 0) != up]
    o = fc["h"][h]
    said = f"Said {o['call']} ({o['p']:.0%} up)"
    moved = f"{fc['name']} {'rose' if up else 'fell'} {abs(ret) * 100:.1f}%"
    fmt = lambda ks: ", ".join(f"{NAMES[k]} {vals[k]:+.2f}" for k in ks)  # noqa: E731
    if o["call"] not in ("UP", "DOWN"):
        text = f"{said}: no call (nothing FIOS has tested beats a coin flip here). {moved}."
    elif (o["call"] == "UP") == up:
        text = f"{said}, right: {moved}." + (f" Helped: {fmt(right)}." if right else "")
    else:
        text = f"{said}, wrong: {moved}." + (f" Pointed the wrong way: {fmt(wrong)}." if wrong else
                                            " No input pointed the wrong way strongly: the move came from outside "
                                            "what FIOS watches.")
        if right:
            text += f" Pointed the right way: {fmt(right)}."
        if "news" in wrong and fc.get("why"):
            text += f" News behind it: {'; '.join(fc['why'][:2])}."
    return {"right": right, "wrong": wrong, "text": text}


def score(fc: dict, h: str, ret: float) -> dict:
    y = 1.0 if ret > 0 else 0.0
    o = fc["h"][h]
    out = {"ret": round(ret, 5), "up": ret > 0, "brier": round((o["p"] - y) ** 2, 4),
           "hit": None if o["call"] not in ("UP", "DOWN") else (o["call"] == "UP") == (ret > 0)}
    if o.get("p_ch") is not None:
        out["brier_ch"] = round((o["p_ch"] - y) ** 2, 4)
        out["hit_ch"] = None if o["call_ch"] == "FLAT" else (o["call_ch"] == "UP") == (ret > 0)
    out.update(explain(fc, h, ret))
    return out


def _call(p: float) -> str:
    return "UP" if p >= 0.55 else "DOWN" if p <= 0.45 else "FLAT"


def record_stats(rows: list[dict], suffix: str = "") -> dict:
    hits = [r["hit" + suffix] for r in rows if r.get("hit" + suffix) is not None]
    br = [r["brier" + suffix] for r in rows if r.get("brier" + suffix) is not None]
    return {"n": len(br), "calls": len(hits), "hit": round(sum(hits) / len(hits), 3) if hits else None,
            "brier": round(sum(br) / len(br), 4) if br else None}


def promoted(rows: list[dict]) -> bool:
    """The challenger replaces the shipped forecast only once its live record is better on enough forecasts."""
    both = [r for r in rows if r.get("brier_ch") is not None]
    if len(both) < PROMOTE_MIN:
        return False
    a, b = record_stats(both), record_stats(both, "_ch")
    return (b["brier"] or 1) <= (a["brier"] or 1) - PROMOTE_BRIER and (b["hit"] or 0) >= (a["hit"] or 0)


# ───────────────────────── storage and the daily job ─────────────────────────

async def load() -> dict:
    from app.signals import ledger
    try:
        return await ledger._get(PATH) or {"forecasts": []}
    except Exception as e:  # noqa: BLE001
        logger.warning("commodity track unavailable: %s", str(e) or type(e).__name__)
        return {"forecasts": []}


async def save(track: dict) -> None:
    from app.signals import ledger
    await ledger._put(PATH, track)


async def _bars(key: str, rng: str) -> dict[str, list[float]]:
    from app.signals import market, outlook
    return await market.daily_ohlc(outlook.COMMODITIES[key]["yahoo"], rng)


async def record(track: dict, out: dict, now: datetime) -> int:
    """Write today's forecasts (once per IST date): price and date of the latest futures bar, the inputs,
    the shipped forecast and the challenger's."""
    day = now.astimezone(IST).strftime("%Y-%m-%d")
    have = {(fc["day"], fc["key"]) for fc in track["forecasts"]}
    n = 0
    for c in out.get("commodities", []):
        if (day, c["id"]) in have:
            continue
        bars = await _bars(c["id"], "1mo")
        if not bars:
            continue
        anchor = max(d for d in bars if d <= day) if any(d <= day for d in bars) else None
        if not anchor:
            continue
        f = c["features"]
        fc = {"day": day, "key": c["id"], "name": c["name"], "anchor": anchor, "price": float(bars[anchor][3]),
              "feats": {k: f.get(k) for k in FEATS}, "jev": {h: (c.get("jev") or {}).get(f"up{h}") for h in HORIZONS},
              "why": [w["label"] for w in f.get("why", [])[:3]], "h": {}, "settled": {}}
        for h in HORIZONS:
            o = c["outlook"][h]
            b = challenger(c["id"], h, track, day)
            p_ch = prob(b, xvec(fc["feats"], fc["jev"][h])) if b is not None else None
            fc["h"][h] = {"p": o["p_up"], "call": o["call"], "p_ch": p_ch, "call_ch": _call(p_ch) if p_ch is not None else None}
        track["forecasts"].append(fc)
        n += 1
    return n


async def settle(track: dict) -> int:
    """Score every forecast whose 5 / 20 trading days have passed, on the futures' daily closes."""
    n = 0
    bars_by: dict[str, dict] = {}
    for fc in track["forecasts"]:
        for h in HORIZONS:
            if (fc.get("settled") or {}).get(h):
                continue
            if fc["key"] not in bars_by:
                bars_by[fc["key"]] = await _bars(fc["key"], "6mo")
            after = sorted(d for d in bars_by[fc["key"]] if d > fc["anchor"])
            if len(after) < int(h) or not fc.get("price"):
                continue
            exit_px = bars_by[fc["key"]][after[int(h) - 1]][3]
            fc.setdefault("settled", {})[h] = {**score(fc, h, exit_px / fc["price"] - 1), "on": after[int(h) - 1]}
            n += 1
    return n


async def daily(out: dict | None, now: datetime | None = None) -> dict:
    """The evening job: settle what is due, then record today's forecasts."""
    now = now or datetime.now(timezone.utc)
    async with _lock:
        track = await load()
        settled = await settle(track)
        recorded = await record(track, out, now) if out and out.get("commodities") else 0
        if settled or recorded:
            await save(track)
    return {"settled": settled, "recorded": recorded}


# ───────────────────────── what the dashboard shows ─────────────────────────

def backtest_check() -> dict:
    f = REPORTS / "bt_commod_check.json"
    try:
        return json.loads(f.read_text()) if f.exists() else {}
    except (OSError, ValueError):
        return {}


def input_reliability(key: str, h: str, track: dict) -> dict:
    """How often each input pointed the right way when it leaned (last year's rows + live)."""
    out = {}
    rows = training_rows(key, h, track)
    for k in (*FEATS, "jev"):
        pts = []
        for r in rows:
            v = (2 * (r["jev"][h] - 0.5) if r["jev"].get(h) is not None else None) if k == "jev" else r["feats"].get(k)
            if v is not None and abs(v) >= LEAN:
                pts.append((v > 0) == (r["ret"][h] > 0))
        out[k] = {"n": len(pts), "right": round(sum(pts) / len(pts), 3) if pts else None}
    return out


async def report() -> dict:
    return build_report(await load())


def build_report(track: dict) -> dict:
    day = datetime.now(IST).strftime("%Y-%m-%d")
    bt = backtest_check()
    rows_out = []
    for key in sorted({fc["key"] for fc in track["forecasts"]} | set(seed_rows())):
        for h in HORIZONS:
            settled = [fc["settled"][h] for fc in track["forecasts"] if fc["key"] == key and (fc.get("settled") or {}).get(h)]
            rows_out.append({
                "key": key, "h": h, "live": record_stats(settled), "live_challenger": record_stats(settled, "_ch"),
                "promoted": promoted(settled), "inputs": input_reliability(key, h, track),
                "backtest": (bt.get("commodities") or {}).get(key, {}).get(h)})
    recent = []
    for fc in sorted(track["forecasts"], key=lambda f: f["day"], reverse=True):
        for h in HORIZONS:
            s = (fc.get("settled") or {}).get(h)
            if s:
                recent.append({"day": fc["day"], "key": fc["key"], "name": fc["name"], "h": h, "on": s.get("on"),
                               "call": fc["h"][h]["call"], "p": fc["h"][h]["p"], "ret": s["ret"], "hit": s["hit"],
                               "text": s["text"], "wrong": s["wrong"]})
    recent.sort(key=lambda r: r["on"] or "", reverse=True)
    pending = sum(1 for fc in track["forecasts"] for h in HORIZONS if not (fc.get("settled") or {}).get(h))
    return {"as_of": day, "summary": rows_out, "recent": recent[:40], "pending": pending,
            "recorded_days": len({fc["day"] for fc in track["forecasts"]}),
            "backtest_period": bt.get("period"), "backtest_note": bt.get("note"),
            "how": "Each trading-day evening FIOS writes down its forecast for every commodity; after 5 and 20 "
                   "trading days it checks the real price. A challenger learns from the misses and replaces the "
                   f"forecast only when its own live record is better over at least {PROMOTE_MIN} forecasts. "
                   "None of this changes the stock signals."}


async def view(out: dict) -> dict:
    """The outlook as shown: each commodity gets its live record and, if promoted, the challenger's forecast."""
    track = await load()
    rep = build_report(track)
    day = rep["as_of"]
    by = {(r["key"], r["h"]): r for r in rep.get("summary", [])}
    res = {**out, "commodities": []}
    for c in out.get("commodities", []):
        chk = {}
        for h in HORIZONS:
            r = by.get((c["id"], h)) or {}
            b = challenger(c["id"], h, track, day)
            p_ch = prob(b, xvec(c["features"], (c.get("jev") or {}).get(f"up{h}"))) if b is not None else None
            chk[h] = {"live": r.get("live"), "live_challenger": r.get("live_challenger"),
                      "backtest": r.get("backtest"), "promoted": bool(r.get("promoted")),
                      "p_challenger": round(p_ch, 3) if p_ch is not None else None,
                      "shown": "challenger" if r.get("promoted") and p_ch is not None else "outlook"}
        res["commodities"].append({**c, "check": chk})
    res["check_as_of"] = day
    res["check_how"] = rep["how"]
    return res
