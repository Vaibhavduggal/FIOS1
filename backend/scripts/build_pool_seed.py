"""Seed the live candidate pool with the backtest year, and check that app.signals.pool's monthly
re-pick reproduces scripts/bt_walkforward.py (Jev-weighted variant).

    python scripts/build_pool_seed.py   -> app/signals/data/pool_seed.json, reports/pool_walkforward.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bt_analyze import load  # noqa: E402

from app.signals import pool  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def build() -> dict:
    rows = load(ROOT / "reports/bt_rows.csv")
    nx = json.loads((ROOT / "cache/prices/_NSEI.json").read_text())
    nd = sorted(nx)
    ngap = {nd[i]: nx[nd[i]][0] / nx[nd[i - 1]][3] - 1 for i in range(1, len(nd))}
    days: dict[str, dict] = {d: {"cands": []} for d in sorted({r["day"] for r in rows})}
    for r in rows:
        d = days[r["day"]]
        if r["variant"] == "jevsoft":
            for f in ("vix_pct", "nifty_tr5"):
                v = r.get(f)
                if v not in (None, "") and d.get(f) is None:
                    d[f] = round(float(v), 5)
        if r["variant"] != "jevsoft" or r["call_h1"] not in ("SELL", "STRONG SELL") or r["r_oc"] is None:
            continue
        v = r.get("velocity")
        d["cands"].append({"t": r["ticker"], "net": round(float(r["net"]), 3), "vel": float(v) if v not in (None, "") else None,
                           "r_oc": round(float(r["r_oc"]), 5)})
    for d, rec in days.items():
        rec["ngap"] = round(ngap[d], 5) if d in ngap else None
    return {"source": "scripts/build_pool_seed.py from reports/bt_rows.csv (Jev-weighted SELL 1D candidates)",
            "days": days}


def walkforward(days: dict, start: str = "2026-03") -> dict:
    months = sorted({d[:7] for d in days if d[:7] >= start})
    oos, picks = [], []
    for m in months:
        pk = pool.pick(days, m)
        picks.append({"month": m, **pk})
        oos += [pool.day_return(days[d], pk["rule"]) for d in sorted(days) if d[:7] == m]
    capped = []
    for m, pk in zip(months, picks):
        r = {**pk["rule"], "k": min(pk["rule"]["k"], pool.K_CAP)}
        capped += [pool.day_return(days[d], r) for d in sorted(days) if d[:7] == m]
    return {"days": len(oos), "avg_day_pct": round(sum(oos) / len(oos) * 100, 3), "t": round(pool.tstat(oos), 2),
            "k_capped_5": {"avg_day_pct": round(sum(capped) / len(capped) * 100, 3), "t": round(pool.tstat(capped), 2)},
            "picks": picks}


if __name__ == "__main__":
    s = build()
    (ROOT / "app/signals/data/pool_seed.json").write_text(json.dumps(s, separators=(",", ":")))
    res = walkforward(s["days"])
    (ROOT / "reports/pool_walkforward.json").write_text(json.dumps(res, indent=1))
    print({k: v for k, v in res.items() if k != "picks"})
    for p in res["picks"]:
        print(p["month"], p["rule"], p["past_t"])
