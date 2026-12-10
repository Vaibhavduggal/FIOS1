"""Walk-forward backtest of the commodity outlook (app/signals/outlook.py).

For every cached trading day D (GDELT window = 24h before 09:15 IST on D):
  inputs  events from that window (Jev-soft weighted, as live), commodity and macro closes dated
          before D, PortWatch oil flows dated at least 6 days before D (its publishing lag)
  outcome commodity return from the last close before D to 5 and 20 bars later
Jev is asked once per commodity per day (no dates in the state), answers cached.

Usage: python scripts/bt_commodity.py [collect|analyze|all] [--no-jev]
Writes reports/bt_commodity_rows.csv, reports/bt_commodity.json and the calibration into
app/signals/data/rules.json["commodities"].
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import math
import sys
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bt_collect import HEADERS, IST, load_day, ohlc  # noqa: E402
from bt_run import make_jev_weigh  # noqa: E402

from app.signals import jev, outlook, physical  # noqa: E402
from app.signals.engine import build_events  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ROWS = ROOT / "reports/bt_commodity_rows.csv"
JEV_CACHE = ROOT / "cache/jev_commodity.json"
FLOW_CACHE = ROOT / "cache/oil_flows.json"
DAYS = sorted(p.name[:10] for p in (ROOT / "cache/gdelt_days").glob("*.json.gz"))


async def collect(use_jev: bool = True) -> None:
    async with httpx.AsyncClient(headers=HEADERS, timeout=60, follow_redirects=True) as c:
        syms = [v["yahoo"] for v in outlook.COMMODITIES.values()] + list(outlook.MACRO_SYMS.values())
        px = {s: await ohlc(c, s, "5y") for s in syms}
    if FLOW_CACHE.exists():
        series = json.loads(FLOW_CACHE.read_text())
    else:
        async with httpx.AsyncClient(timeout=60, headers=physical.UA) as c:
            series = await physical.oil_flow_series(c, "2024-09-01")
        FLOW_CACHE.write_text(json.dumps(series))
    weighers, n = make_jev_weigh()
    weigh = weighers["jevsoft"]
    answers = json.loads(JEV_CACHE.read_text()) if JEV_CACHE.exists() else {}
    rows = []
    async with httpx.AsyncClient(timeout=20) as jc:
        for i, day in enumerate(DAYS):
            items = load_day(day)
            if not items:
                continue
            now = datetime.strptime(day + " 09:15", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
            events = build_events(items, now=now, weigh=weigh)
            flows = physical.flow_index(series, (now - timedelta(days=6)).strftime("%Y-%m-%d"))
            macro_px = {k: [px[s][d][3] for d in sorted(px[s]) if d < day][-300:] for k, s in outlook.MACRO_SYMS.items()}
            for key, cfg in outlook.COMMODITIES.items():
                hist = px[cfg["yahoo"]]
                dates = sorted(hist)
                before = [d for d in dates if d < day]
                if len(before) < 80:
                    continue
                closes = [hist[d][3] for d in before][-300:]
                after = [d for d in dates if d >= day]
                entry = closes[-1]
                f = outlook.features(key, events, closes, macro_px, flows)
                row = {"day": day, "key": key, "news": f["news"], "news_raw": f["news_raw"],
                       "momentum": f["momentum"], "macro": f["macro"], "physical": f["physical"],
                       "score": f["score"], "vol_d": f["vol_d"],
                       "r5": hist[after[4]][3] / entry - 1 if len(after) >= 5 else None,
                       "r20": hist[after[19]][3] / entry - 1 if len(after) >= 20 else None}
                if use_jev and jev.enabled():
                    state = outlook.jev_state(key, f, flows if cfg["physical"] else None)
                    hk = hashlib.sha1(f"{key}|{state}".encode()).hexdigest()[:20]
                    if hk not in answers:
                        try:
                            answers[hk] = await outlook.ask_jev(jc, key, state)
                        except Exception as e:  # noqa: BLE001
                            print("jev fail", day, key, e)
                            answers[hk] = None
                    a = answers.get(hk) or {}
                    row["jev5"], row["jev20"] = a.get("up5"), a.get("up20")
                rows.append(row)
            if i % 25 == 0:
                JEV_CACHE.write_text(json.dumps(answers))
                print(day, len(rows), "jev answers", len(answers), flush=True)
    JEV_CACHE.write_text(json.dumps(answers))
    with ROWS.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=sorted({k for r in rows for k in r}))
        w.writeheader()
        w.writerows(rows)
    print("rows", len(rows))


def _f(v):
    return float(v) if v not in (None, "") else None


def stat(xs: list[tuple[float, float]], step: int) -> dict:
    """Directional hit rate, mean signed return, IC; t from non-overlapping samples (every step-th)."""
    xs = [(s, r) for s, r in xs if s is not None and r is not None and abs(s) > 1e-9]
    if len(xs) < 10:
        return {"n": len(xs)}
    hit = np.mean([(s > 0) == (r > 0) for s, r in xs])
    sr = [math.copysign(1, s) * r for s, r in xs]
    ic = float(np.corrcoef([s for s, _ in xs], [r for _, r in xs])[0, 1])
    sub = sr[::step]
    t = float(np.mean(sub) / (np.std(sub, ddof=1) / math.sqrt(len(sub)))) if len(sub) > 2 and np.std(sub) > 0 else 0.0
    return {"n": len(xs), "hit": round(float(hit), 3), "avg_pct": round(float(np.mean(sr)) * 100, 2),
            "ic": round(ic, 3), "t_indep": round(t, 2), "n_indep": len(sub)}


def analyze() -> dict:
    rows = list(csv.DictReader(ROWS.open()))
    days = sorted({r["day"] for r in rows})
    cut = days[int(len(days) * 2 / 3)]
    report: dict = {"period": [days[0], days[-1]], "test_from": cut, "commodities": {}}
    calib: dict = {}
    for key in outlook.COMMODITIES:
        rk = [r for r in rows if r["key"] == key]
        rep = {}
        calib[key] = {}
        for h in (5, 20):
            tgt = f"r{h}"
            sigs = {c: (lambda r, c=c: _f(r[c])) for c in ("news", "momentum", "macro", "physical", "score")}
            sigs["jev"] = lambda r, h=h: (_f(r.get(f"jev{h}")) - 0.5) if _f(r.get(f"jev{h}")) is not None else None
            sigs["combined"] = lambda r, h=h: (0.5 * 0.15 * _f(r["score"]) +
                                               0.5 * ((_f(r.get(f"jev{h}")) or 0.5) - 0.5))
            res = {}
            for name, fn in sigs.items():
                res[name] = {part: stat([(fn(r), _f(r[tgt])) for r in rk if sel(r["day"])], h)
                             for part, sel in (("train", lambda d: d < cut), ("test", lambda d: d >= cut),
                                               ("all", lambda d: True))}
            # choose inputs on TRAIN only, then judge the resulting mix on the unseen TEST months
            inputs = [nm for nm in ("news", "momentum", "macro", "physical")
                      if (res[nm]["train"].get("hit") or 0) >= 0.53 and (res[nm]["train"].get("avg_pct") or 0) > 0]
            mix = (lambda r, inputs=inputs: sum(_f(r[c]) or 0 for c in inputs) / len(inputs)) if inputs else (lambda r: None)
            res["chosen_mix"] = {part: stat([(mix(r), _f(r[tgt])) for r in rk if sel(r["day"])], h)
                                 for part, sel in (("train", lambda d: d < cut), ("test", lambda d: d >= cut))}
            rep[str(h)] = res
            t = res["chosen_mix"]["test"]
            # 'proven' needs enough independent periods: a 20-day horizon over ~4 unseen months is only ~4
            # non-overlapping calls, too few to tell skill from luck however good the hit rate looks
            tested_rule = (bool(inputs) and (t.get("hit") or 0) >= 0.53 and (t.get("avg_pct") or 0) > 0
                           and (t.get("n_indep") or 0) >= 8 and (t.get("t_indep") or 0) >= 1.65)
            jt = res["jev"]
            tested_jev = all((jt[p].get("hit") or 0) >= 0.53 and (jt[p].get("avg_pct") or 0) > 0 for p in ("train", "test"))
            calib[key][str(h)] = {
                "inputs": inputs, "rule_slope": 0.15 if tested_rule else 0.04,
                "jev_weight": 0.5 if tested_jev else 0.15,
                "tested": {"rule": tested_rule, "jev": tested_jev},
                "record": {"model": t, "jev": jt["test"], **{nm: res[nm]["test"] for nm in ("news", "momentum", "macro", "physical")}},
            }
        report["commodities"][key] = rep
    (ROOT / "reports/bt_commodity.json").write_text(json.dumps(report, indent=1))
    rp = ROOT / "app/signals/data/rules.json"
    cfg = json.loads(rp.read_text())
    cfg["commodities"] = calib
    cfg["commodities_meta"] = {"period": report["period"], "test_from": cut,
                               "note": "Inputs are chosen on the train period. A commodity call is 'proven' only if the chosen mix "
                                       "hit >=53% with positive average return on the unseen period AND that rests on "
                                       ">=8 independent (non-overlapping) periods with t >= 1.65."}
    rp.write_text(json.dumps(cfg, indent=1))
    return report


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    if mode in ("collect", "all"):
        asyncio.run(collect("--no-jev" not in sys.argv))
    if mode in ("analyze", "all"):
        rep = analyze()
        for key, hs in rep["commodities"].items():
            for h, res in hs.items():
                print(f"== {key} {h}D")
                for nm, parts in res.items():
                    print(f"   {nm:9}", {p: (v.get("n"), v.get("hit"), v.get("avg_pct"), v.get("ic"), v.get("t_indep"))
                                         for p, v in parts.items()})
