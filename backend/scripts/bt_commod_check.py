"""Walk-forward check of the commodity forecasts and the self-correcting challenger over last year's rows
(reports/bt_commodity_rows.csv), with the live code (app.signals.commodlearn, app.signals.outlook).

For each day the challenger is fitted only on rows whose 5 / 20 trading days had already passed, then
asked for that day. The shipped outlook (outlook.combine with the tested calibration) is scored on the same
days. Writes reports/bt_commod_check.json, which the dashboard shows next to the live record.

Run: python scripts/bt_commod_check.py
"""

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.signals import commodlearn as cl, outlook, rules  # noqa: E402

calib = rules.config().get("commodities") or {}
meta = rules.config().get("commodities_meta") or {}
TEST_FROM = meta.get("test_from", "2026-08-07")
WARM = 60  # forecasts before the challenger is asked (it needs a history to learn from)


def shipped(r: dict, key: str, h: str) -> tuple[float, str]:
    f = {**r["feats"], "score": sum(outlook.WEIGHTS[k] * (r["feats"].get(k) or 0) for k in outlook.WEIGHTS)}
    o = outlook.combine(f, {f"up{h}": r["jev"].get(h)}, calib.get(key), key)[h]
    return o["p_up"], o["call"]


def stats(rows: list[tuple]) -> dict:
    if not rows:
        return {"n": 0}
    calls = [r for r in rows if r[0] in ("UP", "DOWN")]
    hits = [(r[0] == "UP") == (r[2] > 0) for r in calls]
    return {"n": len(rows), "calls": len(calls), "hit": round(float(np.mean(hits)), 3) if hits else None,
            "brier": round(float(np.mean([(r[1] - (1.0 if r[2] > 0 else 0.0)) ** 2 for r in rows])), 4),
            "avg_pct": round(float(np.mean([(1 if r[0] == "UP" else -1) * r[2] for r in calls])) * 100, 2) if calls else None}


def main() -> None:
    seed = cl.seed_rows()
    out: dict = {"period": meta.get("period"), "test_from": TEST_FROM, "commodities": {},
                 "note": "Walk-forward over last year: the challenger only ever learns from forecasts whose outcome was "
                         "already known. 'test' = the months after the outlook's inputs were chosen. Brier score: "
                         "0.25 is a coin flip, lower is better. The outlook here is the shipped one: the 2000-2026 base "
                         "rate where it beat a coin flip, no call elsewhere."}
    for key, rows in seed.items():
        out["commodities"][key] = {}
        for h in cl.HORIZONS:
            ok = [r for r in rows if r["ret"].get(h) is not None]
            seg = {"early": {"outlook": [], "challenger": []}, "test": {"outlook": [], "challenger": []}}
            for t in range(WARM, len(ok)):
                known = ok[:max(t - int(h), 0)]
                if len(known) < 40:
                    continue
                n = len(known)
                X = np.array([cl.xvec(r["feats"], r["jev"].get(h)) for r in known])
                y = np.array([1.0 if r["ret"][h] > 0 else 0.0 for r in known])
                w = np.array([0.5 ** ((n - 1 - i) / cl.HALF) for i in range(n)])
                p_ch = cl.prob(cl.fit(X, y, w), cl.xvec(ok[t]["feats"], ok[t]["jev"].get(h)))
                p_o, call_o = shipped(ok[t], key, h)
                s = "test" if ok[t]["day"] >= TEST_FROM else "early"
                seg[s]["outlook"].append((call_o, p_o, ok[t]["ret"][h]))
                seg[s]["challenger"].append((cl._call(p_ch), p_ch, ok[t]["ret"][h]))
            out["commodities"][key][h] = {s: {m: stats(v) for m, v in d.items()} for s, d in seg.items()}
            t_ = out["commodities"][key][h]["test"]
            print(f"{key:7} {h:>2}d  test outlook {t_['outlook']}  challenger {t_['challenger']}")
    Path(__file__).resolve().parents[1].joinpath("reports", "bt_commod_check.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
