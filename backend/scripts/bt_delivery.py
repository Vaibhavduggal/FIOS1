"""Does delivery % (Tapetide, cache/tapetide/deliv from tapetide_fetch.py) make the live strategy better?

Delivery % is the share of a day's traded shares that were actually delivered (held overnight) rather
than squared off the same day. Feature for an order on day d: the stock's delivery % on the last session
before d, divided by its mean over the 20 sessions before that (dr). Only stocks with fetched data are
touched; every other order keeps its live size.

Same protocol as bt_meta stage 2, decided before looking at any result:
  candidates (layered on the live strategy, which already halves downtrend shorts):
    LO-half / LO-skip: half size / skip shorts when dr is in the bottom third (cut taken on 2022-07..2024-12)
    HI-half / HI-skip: the same for the top third
  a candidate passes on 2022-07..2024-12 if it ends above live with normal and 0.1%-worse fills, its worst
  drop is at most 1 point deeper, and it beats live in 2022-07..2023-12 and in 2024 separately;
  of those that pass, the best 2022-24 end is frozen and tested once on 2025-01..2026-11. It is adopted
  only if it beats live there with normal and worse fills and its worst drop is at most 1 point deeper.
-> reports/bt_delivery.json"""
import bisect
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_fullfeed as FF  # noqa: E402
import bt_learn as L  # noqa: E402
import bt_meta as M  # noqa: E402
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DELIV = ROOT / "cache" / "tapetide" / "deliv"
DEV, TEST = (M.BUILD[0], M.CHECK[1]), ("2025-01", "2026-11")


def load():
    out = {}
    for t, st in STOCK_BY_TICKER.items():
        f = DELIV / f"{st.yahoo.removesuffix('.NS')}.json"
        if f.exists():
            s = json.loads(f.read_text())
            if not s.get("done"):          # partly fetched: would cover only recent months
                continue
            rows = sorted((d, r[2]) for d, r in s["rows"].items() if isinstance(r[2], (int, float)) and r[2] > 0)
            if rows:
                out[t] = ([d for d, _ in rows], [v for _, v in rows])
    return out


def ratio(dv, t, d):
    if t not in dv:
        return None
    dates, vals = dv[t]
    i = bisect.bisect_left(dates, d) - 1          # last session strictly before d
    if i < 20:
        return None
    base = np.mean(vals[i - 20:i])
    return vals[i] / base if base > 0 else None


def books(od, span, fn):
    out = {"rule": {}, "learner": {}}
    for d, lst in od.items():
        if M.in_span(d, span):
            for b in out:
                out[b][d] = [{"t": o["t"], "side": -1, "lim": o["lim"], "m": o["m"],
                              "w": (0.5 if o["f"]["trend_dn"] > 0 else 1.0) * fn(d, o)} for o in lst if o["book"] == b]
    return out


def run(od, span, fn, worse=0.0):
    return FF.sim(books(od, span, fn), first=span[0], last=span[1], worse=worse)


def main():
    dv = load()
    days, sigma, cache_of, sectors = L.load()
    M.SECT[:] = sectors
    FF.SIG.update(sigma)
    od = M.orders(days, cache_of, sigma, FF.Globals())
    dr = {(d, o["t"]): ratio(dv, o["t"], d) for d, lst in od.items() for o in lst}

    dev_rows = [(dr[(d, o["t"])], o["ret"]) for d, lst in od.items() if M.in_span(d, DEV)
                for o in lst if o["ret"] is not None]
    have = [(x, r) for x, r in dev_rows if x is not None]
    lo, hi = (float(np.quantile([x for x, _ in have], q)) for q in (1 / 3, 2 / 3))
    terc = {name: [r for x, r in have if sel(x)] for name, sel in
            (("low", lambda x: x <= lo), ("mid", lambda x: lo < x < hi), ("high", lambda x: x >= hi))}
    diag = {"stocks_with_data": len(dv), "dev_orders": len(dev_rows), "dev_orders_with_dr": len(have),
            "cuts": [round(lo, 3), round(hi, 3)],
            "dev_short_profit_pct_by_tercile": {k: {"n": len(v), "avg_short_pct": round(-100 * float(np.mean(v)), 3)}
                                                for k, v in terc.items()}}
    print(json.dumps(diag, indent=1), flush=True)

    def x(d, o):
        return dr[(d, o["t"])]
    cands = {"LO-half": lambda d, o: 0.5 if x(d, o) is not None and x(d, o) <= lo else 1.0,
             "LO-skip": lambda d, o: 0.0 if x(d, o) is not None and x(d, o) <= lo else 1.0,
             "HI-half": lambda d, o: 0.5 if x(d, o) is not None and x(d, o) >= hi else 1.0,
             "HI-skip": lambda d, o: 0.0 if x(d, o) is not None and x(d, o) >= hi else 1.0}
    live = lambda d, o: 1.0  # noqa: E731

    def ev(fn):
        return {"dev": run(od, DEV, fn), "dev_worse": run(od, DEV, fn, 0.001),
                "h1": run(od, M.BUILD, fn), "h2": run(od, M.CHECK, fn)}
    base = ev(live)
    res, passed = {"live": base}, []
    for n, fn in cands.items():
        e = ev(fn)
        ok = (e["dev"]["end_rs"] > base["dev"]["end_rs"] and e["dev"]["max_dd_pct"] <= base["dev"]["max_dd_pct"] + 1
              and e["dev_worse"]["end_rs"] > base["dev_worse"]["end_rs"]
              and e["h1"]["end_rs"] > base["h1"]["end_rs"] and e["h2"]["end_rs"] > base["h2"]["end_rs"])
        res[n] = {**e, "passed": ok}
        passed += [n] if ok else []
        print(f"{n:8s} dev {e['dev']['end_rs']} dd {e['dev']['max_dd_pct']} worse {e['dev_worse']['end_rs']} "
              f"| 22-23 {e['h1']['end_rs']} 2024 {e['h2']['end_rs']} | passed {ok}", flush=True)
    print(f"live     dev {base['dev']['end_rs']} dd {base['dev']['max_dd_pct']} worse {base['dev_worse']['end_rs']} "
          f"| 22-23 {base['h1']['end_rs']} 2024 {base['h2']['end_rs']}", flush=True)

    rep = {"diagnostic": diag, "dev": res, "frozen": None, "test": None, "adopt": False}
    if passed:
        best = max(passed, key=lambda n: res[n]["dev"]["end_rs"])
        rep["frozen"] = best
        t = {k: {"live": run(od, TEST, live, w), "new": run(od, TEST, cands[best], w)}
             for k, w in (("normal", 0.0), ("worse", 0.001))}
        rep["test"] = t
        rep["adopt"] = (t["normal"]["new"]["end_rs"] > t["normal"]["live"]["end_rs"]
                        and t["worse"]["new"]["end_rs"] > t["worse"]["live"]["end_rs"]
                        and t["normal"]["new"]["max_dd_pct"] <= t["normal"]["live"]["max_dd_pct"] + 1)
        for k, v in t.items():
            print(f"TEST {best} {k}: live {v['live']['end_rs']} dd {v['live']['max_dd_pct']} | new {v['new']['end_rs']} "
                  f"dd {v['new']['max_dd_pct']}", flush=True)
    print("frozen", rep["frozen"], "adopt", rep["adopt"], flush=True)
    (ROOT / "reports" / "bt_delivery.json").write_text(json.dumps(rep, indent=1, default=str))


if __name__ == "__main__":
    main()
