"""Long-history check of the commodity forecasts: does anything beat a coin flip on years it never saw?

Yahoo continuous front-month futures, daily closes 2000-today (Brent from 2007). Train = up to 2016,
test = 2017 onwards. Outcome = did the price rise over the next 5 / 20 trading days.

Pre-registered before the run (see the commit message of this script):
  1. Price-trend signals (sign of the 20/60/120/250-day move, their blend, dollar and US-yield moves).
     Pass: test hit >= 52% on non-overlapping periods, z >= 1.65 and Brier < 0.25.
  2. The base rate (how often the price rose in the train years), the forecasting baseline.
     Pass: same z >= 1.65 and Brier < 0.25 on the test years, and the train rate at least 2 points from 50%
     (added after the first run: Brent's train rate is 50.0%, which carries no information).
Result (Dec 2026): no pre-registered trend signal passes; the base rate passes for gold (week, month), silver (week)
and copper (week, month). Writes reports/commod_longrun.json, which outlook.combine reads.

Run: python scripts/bt_commod_longrun.py
"""

import asyncio
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.signals import market, outlook  # noqa: E402

TRAIN_END, TEST_FROM = "2016-12-31", "2017-01-01"
MACRO = {"DXY": "DX-Y.NYB", "US10Y": "^TNX"}


async def series(sym: str) -> dict[str, float]:
    async with market._client() as client:
        r = await client.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                             params={"period1": "946684800", "period2": str(int(datetime.now(timezone.utc).timestamp())),
                                     "interval": "1d"})
        r.raise_for_status()
        d = r.json()["chart"]["result"][0]
    out = {}
    for t, c in zip(d["timestamp"], d["indicators"]["quote"][0]["close"]):
        if c and c > 0:
            out[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")] = float(c)
    return out


def stats(pairs: list[tuple[float, float]], step: int, p_fixed: float | None = None) -> dict:
    """pairs = (signal, outcome 1/0). Hit on non-overlapping periods, z vs a coin flip."""
    pts = [(s > 0) == (y > 0) for j, (s, y) in enumerate(pairs) if j % step == 0 and s != 0]
    if not pts:
        return {"n": 0}
    h = float(np.mean(pts))
    return {"n": len(pts), "hit": round(h, 3), "z": round((h - 0.5) / math.sqrt(0.25 / len(pts)), 2)}


async def main() -> None:
    macro = {k: await series(s) for k, s in MACRO.items()}
    out: dict = {"run": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "train_end": TRAIN_END, "test_from": TEST_FROM,
                 "bar": "test: z >= 1.65 vs a coin flip on non-overlapping periods and Brier < 0.25", "commodities": {}}
    for key, cfg in outlook.COMMODITIES.items():
        px = await series(cfg["yahoo"])
        days = sorted(px)
        c = np.array([px[d] for d in days])
        out["commodities"][key] = {}
        for h in (5, 20):
            rows = []
            for i in range(260, len(days) - h):
                s = {f"mom{L}": float(np.sign(math.log(c[i] / c[i - L]))) for L in (20, 60, 120, 250)}
                s["blend"] = float(np.mean(list(s.values())))
                for mk, sign in cfg["macro"].items():
                    a, b = macro[mk].get(days[i - 20]), macro[mk].get(days[i])
                    if a and b:
                        s[mk.lower() + "20"] = float(np.sign(sign * (b - a)))
                rows.append((days[i], s, 1.0 if c[i + h] > c[i] else 0.0))
            tr = [r for r in rows if r[0] <= TRAIN_END]
            te = [r for r in rows if r[0] >= TEST_FROM]
            trend = {}
            for k in rows[-1][1]:
                tr_s = stats([(r[1].get(k, 0), r[2]) for r in tr], h)
                te_s = stats([(r[1].get(k, 0), r[2]) for r in te], h)
                X = np.array([r[1].get(k, 0) for r in tr])
                Y = np.array([r[2] for r in tr])
                bk = float(X @ (Y - 0.5) / (X @ X)) if X @ X else 0.0
                p = np.clip(0.5 + bk * np.array([r[1].get(k, 0) for r in te]), 0.3, 0.7)
                br = float(np.mean((p - np.array([r[2] for r in te])) ** 2))
                trend[k] = {"train": tr_s, "test": {**te_s, "brier": round(br, 4)},
                            "pass": bool(te_s.get("z", 0) >= 1.65 and br < 0.25)}
            # pre-registered pick: the blend, unless another signal beat it by >= 1 point on the train years
            # (only the pick counts: with ~70 signal/commodity/horizon tests, a few pass by luck alone)
            pick = "blend"
            best = max(trend, key=lambda k: trend[k]["train"].get("hit") or 0)
            if (trend[best]["train"].get("hit") or 0) >= (trend["blend"]["train"].get("hit") or 0) + 0.01:
                pick = best
            p_tr = float(np.mean([r[2] for r in tr]))
            side = 1.0 if p_tr > 0.5 else -1.0
            base_te = stats([(side, r[2]) for r in te], h)
            br = float(np.mean([(p_tr - r[2]) ** 2 for r in te]))
            # a base rate within 2 points of 50% says nothing (Brent's train rate is 50.0%): no call
            beats = bool(abs(p_tr - 0.5) >= 0.02 and base_te.get("z", 0) >= 1.65 and br < 0.25)
            out["commodities"][key][str(h)] = {
                "base_rate": round(float(np.mean([r[2] for r in rows])), 3),  # all years: what live forecasts use
                "train_rate": round(p_tr, 3), "test_rate": round(float(np.mean([r[2] for r in te])), 3),
                "base_test": {**base_te, "brier": round(br, 4)}, "beats_coin": beats,
                "first_day": days[0], "trend": trend, "trend_pick": pick, "trend_pick_pass": trend[pick]["pass"],
                "trend_pass_any_unplanned": [k for k, v in trend.items() if v["pass"]]}
            print(f"{key:7}{h:>3}d base {p_tr:.3f} test hit {base_te.get('hit')} z {base_te.get('z')} brier {br:.4f} "
                  f"-> {'beats a coin flip' if beats else 'no edge'} | trend pick {pick}: {'PASS' if trend[pick]['pass'] else 'fail'}")
    Path(__file__).resolve().parents[1].joinpath("reports", "commod_longrun.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
