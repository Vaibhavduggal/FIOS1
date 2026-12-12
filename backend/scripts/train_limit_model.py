"""Build app/signals/data/limit_model.json: the running sums of every SELL 1D call of Jan 2022 - Dec 2026
(bt_learn.load: jevsoft candidates of cache/bt2022 and cache) for app.signals.limitlearn, plus a check that
the sums-based ridge equals the walk-forward model of scripts/bt_limit.py.

    python scripts/train_limit_model.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from sklearn.linear_model import Ridge

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import bt_learn as L  # noqa: E402
from app.signals import limitlearn as LL  # noqa: E402


def raw(x: dict, c: dict) -> dict:
    return {"vix_pct": x.get("vix_pct"), "nifty_tr5": x.get("nifty_tr5"), "nifty_tr20": x.get("nifty_tr20"),
            "net": c["net"], "vel": c["vel"], "jev": c["jev"], "sig": c["sig"], "pre": c["pre"], "age": c["age"],
            "nev": c["nev"], "pub": c["pub"], "lint": c["lint"], "sector": c["sector"], "driver": c["driver"]}


def main():
    days, _, _, sectors = L.load()
    s = LL.Sums(len(LL.BASE) + len(sectors) + len(LL.DRIVERS))
    X, y = [], []
    for d in sorted(days):
        for c in days[d]["cands"]:
            v = LL.vector(raw(days[d], c), sectors)
            s.add(v, LL.target(c["r_oc"]))
            X.append(v)
            y.append(LL.target(c["r_oc"]))
    X, y = np.array(X), np.array(y)
    mu, sd = X.mean(0), X.std(0) + 1e-9
    ref = Ridge(alpha=LL.ALPHA).fit((X - mu) / sd, y)
    m = s.fit()
    diff = float(np.max(np.abs(m.predict(X) - ref.predict((X - mu) / sd))))
    print(f"{s.n} calls, {len(sectors)} sectors, sums vs sklearn max prediction difference {diff:.2e}")
    assert diff < 1e-8
    out = {"trained_through": max(days), "trained_from": min(days), "sectors": sectors, "alpha": LL.ALPHA,
           "features": LL.BASE + [f"sector:{x}" for x in sectors] + [f"driver:{x}" for x in LL.DRIVERS],
           "sums": s.to_json(),
           "basis": "scripts/bt_limit.py: SELL LIMIT in the pre-open auction at the model's break-even open; "
                    "walk-forward +0.08%/day 2023, +0.10% 2024-25, +0.10% Dec 2025-Dec 2026 after 0.136% costs"}
    LL.DATA.write_text(json.dumps(out))
    print(f"wrote {LL.DATA} ({LL.DATA.stat().st_size // 1024} KB), trained {out['trained_from']} .. {out['trained_through']}")


if __name__ == "__main__":
    main()
