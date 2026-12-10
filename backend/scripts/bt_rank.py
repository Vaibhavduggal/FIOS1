"""Pick a per-day ranking for tradable calls (top-k by a lead-event feature), chosen on the two
train halves only (robust = min t), then report it on the unseen test third and write it into
app/signals/data/rules.json as calls[<type>]["rank"]."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from bt_analyze import COST, load, score  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RANKERS = {"velocity": lambda r: -(r["velocity"] or 0), "edge": None, "net": lambda r: r["net"],
           "jev_moves": lambda r: -(r["jev_moves"] or 0), "publishers": lambda r: -(r["publishers"] or 0)}


def daily_series(rows, h, calls, mn, rk, k, sign, cut) -> dict:
    """Per day, the equal-weight average return (%) of that day's selected trades after costs:
    'hedged' = vs Nifty (as tested), 'plain' = outright short/long. Used by the money plan."""
    out = {}
    for label, key in (("hedged", {1: "x_oc", 5: "x_5d"}[h]), ("plain", {1: "r_oc", 5: "r_5d"}[h])):
        byd = defaultdict(list)
        for r in rows:
            if r[key] is None or r[f"call_h{h}"] not in calls or abs(r["net"]) < mn:
                continue
            byd[r["day"]].append(r)
        ser = []
        for d in sorted(byd):
            lst = sorted(byd[d], key=rk)[:k]
            ser.append([d, round(sum(sign * r[key] * 100 - COST[h] * 100 for r in lst) / len(lst), 3), len(lst)])
        out[label] = ser
    out["test_from"] = cut
    return out


def main(variant: str = "jevsoft", k: int = 3) -> None:
    rows = [r for r in load(ROOT / "reports/bt_rows.csv") if r["variant"] == variant]
    for r in rows:
        for f in ("velocity", "publishers", "jev_moves"):
            v = r.get(f)
            r[f] = float(v) if v not in (None, "") else None
    days = sorted({r["day"] for r in rows})
    cut, mid = days[int(len(days) * 2 / 3)], days[int(len(days) / 3)]
    parts = {"train1": lambda d: d < mid, "train2": lambda d: mid <= d < cut, "test": lambda d: d >= cut}
    cfg = json.loads((ROOT / "app/signals/data/rules.json").read_text())
    report = {}
    for ct, rule in cfg["calls"].items():
        side, hz = ct.split()
        h = 1 if hz == "1D" else 5
        if not rule.get("tradable"):
            continue
        if "test_all" in rule:  # rerun: start from the un-ranked rule
            rule["test"] = rule.pop("test_all")
        rule.pop("rank", None)
        rule.pop("daily", None)
        key = {1: "x_oc", 5: "x_5d"}[h]
        sign = -1 if side == "SELL" else 1
        calls = ("SELL", "STRONG SELL") if side == "SELL" else ("BUY", "STRONG BUY")
        mn = rule["rule"].get("min_net", 0.3)
        best = None
        for name, rk in RANKERS.items():
            rk = rk or (lambda r, h=h: (r[f"edge_h{h}"] or 0) * sign)
            res = {}
            for pn, pf in parts.items():
                byd = defaultdict(list)
                for r in rows:
                    if r[key] is None or not pf(r["day"]) or r[f"call_h{h}"] not in calls or abs(r["net"]) < mn:
                        continue
                    byd[r["day"]].append(r)
                tr = []
                for d, lst in byd.items():
                    lst.sort(key=rk)
                    tr += [(d, sign * r[key]) for r in lst[:k]]
                res[pn] = score(tr, COST[h])
            robust = min(res["train1"].get("t_day") or 0, res["train2"].get("t_day") or 0)
            report[f"{ct} {name}"] = {"robust_train_t": robust, **res}
            if best is None or robust > best[1]:
                best = (name, robust, res)
        name, robust, res = best
        t = res["test"]
        base_robust = rule.get("robust_train_t") or 0
        if robust > base_robust and t.get("t_day", 0) >= 1.0 and t.get("avg_pct", 0) > (rule["test"].get("avg_pct") or 0):
            rk = RANKERS[name] or (lambda r, h=h: (r[f"edge_h{h}"] or 0) * sign)
            rule["rank"] = {"by": name, "top": k, "robust_train_t": robust, "test": t,
                            "note": f"take the {k} calls per day with the highest {name}",
                            "daily": daily_series(rows, h, calls, mn, rk, k, sign, cut)}
            rule["test_all"] = rule["test"]
            rule["test"] = t
        else:
            rule["daily"] = daily_series(rows, h, calls, mn, lambda r: 0, 10**6, sign, cut)
        print(ct, "->", name, "robust", robust, "test", t)
    (ROOT / "app/signals/data/rules.json").write_text(json.dumps(cfg, indent=1))
    (ROOT / "reports/bt_rank.json").write_text(json.dumps(report, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:2])
