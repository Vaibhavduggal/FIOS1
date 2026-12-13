"""
Commodity outlook: will gold, crude and the other key commodities go up or down over the next
week (5 trading days) and month (20 trading days), and which Indian stocks does that move?

Inputs, all known before the call (the same code runs live and in the backtest):
  news      world-event pressure on the commodity from the event engine (GDELT + news), including
            knock-on drivers (Middle East escalation -> crude up, US rates up -> gold down, ...)
  momentum  the commodity's own 20-day trend, scaled by its volatility
  macro     5-day moves in the dollar index and US 10-year yield, scaled by their usual size
  physical  satellite evidence: tanker exports from the big oil terminals (IMF PortWatch AIS)
            for crude, Qatar LNG loadings for gas
Jev reads the whole picture as text and gives its probability of up over each horizon.
"""

from __future__ import annotations

import asyncio
import math
import time

import httpx
import numpy as np

from app.signals import jev
from app.signals.drivers import DRIVER_BY_ID

COMMODITIES: dict[str, dict] = {
    "GOLD": {"name": "Gold", "yahoo": "GC=F", "driver": "gold",
             "links": {"gold": 1.0, "middle_east": 0.5, "russia_ukraine": 0.4, "global_risk": 0.5,
                       "us_rates": -0.6, "india_pakistan": 0.2, "pandemic": 0.3, "rupee_weak": 0.2},
             "macro": {"DXY": -1.0, "US10Y": -1.0}, "physical": None},
    "BRENT": {"name": "Brent crude", "yahoo": "BZ=F", "driver": "crude_oil",
              "links": {"crude_oil": 1.0, "middle_east": 0.8, "russia_ukraine": 0.5, "global_risk": -0.3,
                        "china_stimulus": 0.3, "pandemic": -0.4},
              "macro": {"DXY": -0.5}, "physical": "world_supply"},
    "SILVER": {"name": "Silver", "yahoo": "SI=F", "driver": None,
               "links": {"gold": 0.7, "base_metals": 0.4, "global_risk": 0.2, "us_rates": -0.5},
               "macro": {"DXY": -1.0, "US10Y": -0.5}, "physical": None},
    "NATGAS": {"name": "Natural gas", "yahoo": "NG=F", "driver": "natural_gas",
               "links": {"natural_gas": 1.0, "middle_east": 0.5, "russia_ukraine": 0.5, "heatwave": 0.2},
               "macro": {}, "physical": "qatar_lng"},
    "COPPER": {"name": "Copper", "yahoo": "HG=F", "driver": "base_metals",
               "links": {"base_metals": 1.0, "china_stimulus": 0.7, "global_risk": -0.4},
               "macro": {"DXY": -0.5}, "physical": None},
}
MACRO_SYMS = {"DXY": "DX-Y.NYB", "US10Y": "^TNX"}
WEIGHTS = {"news": 0.35, "momentum": 0.25, "macro": 0.25, "physical": 0.15}
_cache: dict[str, tuple[float, object]] = {}


def _g(e, k):
    return e.get(k) if isinstance(e, dict) else getattr(e, k)


def news_pressure(events, links: dict[str, float]) -> tuple[float, list[dict]]:
    """Signed sum of event strength through the commodity's links, and the events behind it."""
    tot, why = 0.0, []
    for e in events:
        w = links.get(_g(e, "driver"))
        if not w:
            continue
        items = _g(e, "items") or []
        # never feed the outlook its own output: discount events by their share of outlook items
        own = sum(1 for i in items if i.get("source") == "outlook")
        share = 1 - own / len(items) if items else 1.0
        s = _g(e, "direction") * w * (_g(e, "intensity") or 0) * (_g(e, "confidence") or 0) * share
        if abs(s) < 1e-4:
            continue
        tot += s
        items = [i for i in items if i.get("source") != "outlook"]
        why.append({"label": _g(e, "label"), "push": round(s, 3),
                    "headlines": [i["title"] for i in items[:2]]})
    why.sort(key=lambda x: -abs(x["push"]))
    return tot, why


def _ret(px: list[float] | np.ndarray, n: int) -> float | None:
    return float(px[-1] / px[-1 - n] - 1) if len(px) > n and px[-1 - n] > 0 else None


def _z_change(px: list[float] | np.ndarray, n: int = 5, look: int = 250) -> float | None:
    """Last n-day change divided by the usual size of n-day changes over the past year."""
    if len(px) < n + 40:
        return None
    a = np.asarray(px[-look - n:], dtype=float)
    ch = a[n:] - a[:-n]
    sd = float(np.std(ch[:-1])) or 1e-9
    return float(ch[-1] / sd)


def features(key: str, events, px, macro_px: dict[str, list[float]], flows: dict | None) -> dict:
    cfg = COMMODITIES[key]
    p, why = news_pressure(events, cfg["links"])
    r = np.diff(np.log(np.asarray(px[-61:], dtype=float))) if len(px) > 21 else np.array([])
    vol = float(np.std(r[-20:])) if len(r) >= 20 else None
    m20 = _ret(px, 20)
    f = {"news_raw": round(p, 3), "news": round(math.tanh(p), 3), "why": why[:5],
         "ret5": _ret(px, 5), "ret20": m20, "vol_d": vol,
         "momentum": round(math.tanh(m20 / (vol * math.sqrt(20))), 3) if m20 is not None and vol else 0.0}
    mz, parts = 0.0, {}
    for k, coef in cfg["macro"].items():
        z = _z_change(macro_px.get(k) or [])
        if z is not None:
            parts[k] = round(z, 2)
            mz += coef * z
    f["macro_parts"] = parts
    f["macro"] = round(math.tanh(mz / 2), 3)
    ph = None
    if cfg["physical"] and flows and flows.get(cfg["physical"]) and flows[cfg["physical"]].get("change") is not None:
        ch = flows[cfg["physical"]]["change"]
        ph = round(-math.tanh(3 * ch), 3)  # less supply leaving terminals -> upward price pressure
        f["physical_change"] = ch
    f["physical"] = ph if ph is not None else 0.0
    f["score"] = round(sum(WEIGHTS[k] * f[k] for k in WEIGHTS), 3)
    return f


def jev_state(key: str, f: dict, flows: dict | None) -> str:
    cfg = COMMODITIES[key]
    pct = lambda x: f"{x * 100:+.1f}%" if x is not None else "n/a"  # noqa: E731
    lines = [f"Commodity: {cfg['name']}. Question horizon: the next 5 and 20 trading days.",
             f"Recent price trend: {pct(f['ret5'])} over 5 days, {pct(f['ret20'])} over 20 days "
             f"(daily volatility {pct(f['vol_d'])}).",
             f"World-news pressure on this commodity (positive = pushes price up): {f['news_raw']:+.2f}."]
    if f["macro_parts"]:
        lines.append("Macro, last 5 days in usual-size units: " +
                     ", ".join(f"{'US dollar index' if k == 'DXY' else 'US 10-year yield'} {v:+.1f}"
                               for k, v in f["macro_parts"].items()) + ".")
    if cfg["physical"] and flows:
        for g, row in flows.items():
            if g in ("gulf_inside", "gulf_bypass", "russia", "us", "world_supply", "qatar_lng") and row.get("change") is not None:
                lines.append(f"Satellite ship tracking: {row['label']}: 7-day average {pct(row['change'])} vs the prior "
                             f"90 days" + (f", {pct(row['yoy'])} vs a year ago" if row.get("yoy") is not None else "") + ".")
    if f["why"]:
        lines.append("Main news behind the pressure:")
        for w in f["why"][:4]:
            lines.append(f"- {w['label']} (push {w['push']:+.2f}): " + " | ".join(w["headlines"][:2]))
    return "\n".join(lines)


def jev_questions(key: str) -> dict:
    n = COMMODITIES[key]["name"]
    base = "Given only the information in the state (no hindsight), will the {n} price be higher {span} than it is now?"
    return {"up5": {"type": "noul", "instructions": base.format(n=n, span="5 trading days from now")},
            "up20": {"type": "noul", "instructions": base.format(n=n, span="20 trading days (about a month) from now")}}


async def ask_jev(client: httpx.AsyncClient, key: str, state: str) -> dict:
    url, api_key, model = jev._endpoint()
    r = await client.post(url, headers={"Authorization": f"Bearer {api_key}"},
                          json={"model": model, "state": state[:3000], "questions": jev_questions(key)})
    r.raise_for_status()
    a = jev.parse(r.json())
    return {"up5": a.get("up5"), "up20": a.get("up20")}


def affected_stocks(key: str) -> list[dict]:
    """Stocks the commodity's driver moves, with the sign of the effect when the commodity rises."""
    from app.signals.engine import _targets

    d = DRIVER_BY_ID.get(COMMODITIES[key]["driver"] or "")
    if not d:
        return []
    out = []
    for imp in d.impacts:
        stocks, idx = _targets(imp.target)
        for s in stocks:
            out.append({"ticker": s.ticker, "name": s.name, "sign": imp.sign, "weight": imp.weight, "why": imp.why})
        for i in idx:
            out.append({"ticker": i, "name": i, "sign": imp.sign, "weight": imp.weight, "why": imp.why, "index": True})
    out.sort(key=lambda x: -x["weight"])
    return out


_longrun: dict | None = None


def longrun() -> dict:
    """reports/commod_longrun.json (scripts/bt_commod_longrun.py): 2000-today, what beats a coin flip."""
    global _longrun
    if _longrun is None:
        from pathlib import Path
        import json
        f = Path(__file__).resolve().parents[2] / "reports" / "commod_longrun.json"
        try:
            _longrun = json.loads(f.read_text()).get("commodities", {}) if f.exists() else {}
        except (OSError, ValueError):
            _longrun = {}
    return _longrun


def combine(f: dict, j: dict | None, calib: dict | None, key: str | None = None) -> dict:
    """Probability of up per horizon, shown only when it beats a coin flip on years it never saw.

    The news / trend / dollar / satellite / Jev reading is still computed (p_reading) and shown as context, but
    none of it beat a coin flip: not on last year (calib: no input proven), not over 2017-2026 for the price
    trends (scripts/bt_commod_longrun.py). What did beat a coin flip on 2017-2026 is the base rate: gold,
    silver and copper rise in more weeks than they fall. So the forecast is that base rate where it passed,
    and NO EDGE where nothing passed; a reading that passes its own test later takes over automatically."""
    out = {}
    lr_all = longrun().get(key or "", {})
    for h in (5, 20):
        c = (calib or {}).get(str(h)) or {}
        inputs = c.get("inputs")
        if inputs is None:  # no calibration yet: fixed prior weights
            score = f["score"]
        else:
            score = sum(f.get(k) or 0 for k in inputs) / len(inputs) if inputs else 0.0
        p_rule = 0.5 + c.get("rule_slope", 0.1) * score * (1.5 if inputs is not None else 1)
        pj = (j or {}).get(f"up{h}")
        wj = c.get("jev_weight", 0.3) if pj is not None else 0.0
        p = (1 - wj) * p_rule + wj * (pj if pj is not None else 0.5)
        p = min(0.85, max(0.15, p))
        tested = (c.get("tested") or {}).get("rule", False)
        lr = lr_all.get(str(h)) or {}
        if tested:
            p_up, call, edge = p, "UP" if p >= 0.55 else "DOWN" if p <= 0.45 else "FLAT", "proven"
        elif lr.get("beats_coin"):
            p_up = float(lr["base_rate"])
            call, edge = ("UP" if p_up > 0.5 else "DOWN"), "base_rate"
        else:
            p_up, call, edge = 0.5, "NO EDGE", "none"
        out[str(h)] = {"p_up": round(p_up, 3), "p_reading": round(p, 3), "p_rule": round(p_rule, 3), "p_jev": pj,
                       "inputs": inputs, "call": call, "edge": edge,
                       "base": {k: lr.get(k) for k in ("base_rate", "test_rate", "base_test", "first_day")} if lr else None,
                       "tested": c.get("tested"), "proven": tested, "record": c.get("record")}
    return out


def signal_items(out: dict) -> list:
    """Proven, non-flat commodity outlooks as engine items with explicit hits on the commodity's
    driver, so the stocks it moves (gold financiers, OMCs, paints, airlines, ...) pick them up."""
    from datetime import datetime, timezone

    from app.signals.sources import Item

    items = []
    for c in out.get("commodities", []):
        drv = COMMODITIES[c["id"]]["driver"]
        if not drv:
            continue
        for h in ("5", "20"):
            o = c["outlook"][h]
            if not o.get("proven") or o["call"] == "FLAT":
                continue
            d = 1 if o["call"] == "UP" else -1
            strength = min(1.0, abs(o["p_up"] - 0.5) * 4)
            span = "next week" if h == "5" else "next month"
            items.append(Item(source="outlook", title=f"Commodity outlook: {c['name']} likely {o['call']} {span} "
                                                       f"({o['p_up']:.0%} up; inputs: {', '.join(o['inputs'] or [])})",
                              url="", published=datetime.now(timezone.utc), publisher="FIOS outlook",
                              domain="outlook", credibility=0.8, india=True,
                              extra={"hits": [(drv, d, strength)], "outlook": {"id": c["id"], "h": h, **o}}))
            break  # one item per commodity (the shorter proven horizon)
    return items


async def build(snap: dict) -> dict:
    """Live outlook for every commodity in COMMODITIES."""
    hit = _cache.get("live")
    if hit and time.time() - hit[0] < 600 and hit[1].get("generated_at") == snap.get("generated_at"):
        return hit[1]  # type: ignore[return-value]
    from app.signals import montecarlo, physical, rules

    calib = (rules.config().get("commodities") or {})
    events = snap.get("events", [])
    syms = [c["yahoo"] for c in COMMODITIES.values()] + list(MACRO_SYMS.values())
    hist = dict(zip(syms, await asyncio.gather(*[montecarlo.closes(s) for s in syms], return_exceptions=True)))
    macro_px = {k: list(hist.get(s)) for k, s in MACRO_SYMS.items() if isinstance(hist.get(s), np.ndarray)}
    try:
        flows = await physical.oil_flows()
    except Exception:  # noqa: BLE001
        flows = {}
    rows = []
    async with httpx.AsyncClient(timeout=12) as client:
        async def one(key: str):
            px = hist.get(COMMODITIES[key]["yahoo"])
            if not isinstance(px, np.ndarray):
                return None
            f = features(key, events, px, macro_px, flows)
            j = None
            if jev.enabled():
                ck = f"jev|{key}|{str(snap.get('generated_at'))[:13]}"
                j = _cache.get(ck, (0, None))[1]
                if j is None:
                    try:
                        j = await ask_jev(client, key, jev_state(key, f, flows if COMMODITIES[key]["physical"] else None))
                        _cache[ck] = (time.time(), j)
                    except Exception:  # noqa: BLE001
                        j = None
            return {"id": key, "name": COMMODITIES[key]["name"], "price": round(float(px[-1]), 3),
                    "features": f, "jev": j, "outlook": combine(f, j, calib.get(key), key),
                    "stocks": affected_stocks(key)}
        res = await asyncio.gather(*[one(k) for k in COMMODITIES], return_exceptions=True)
    rows = [r for r in res if isinstance(r, dict)]
    out = {"generated_at": snap.get("generated_at"), "commodities": rows, "flows": flows,
           "weights": WEIGHTS, "calibration_period": (rules.config().get("commodities_meta") or {}).get("period")}
    _cache["live"] = (time.time(), out)
    return out
