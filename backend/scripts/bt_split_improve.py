"""
Improve the live split (old rule + self-learning model) with chart rules chosen on past years, then test ONCE on a
year that played no part in choosing them.

  development  Jul 2022 - Dec 2025 (halves: Jul 2022 - Dec 2023, Jan 2024 - Dec 2025)
  locked test  Jan 2026 - Dec 2026 (fresh Rs15,000 account)

Six chart ideas, fixed before any result was seen (stock chart at yesterday's close, scripts/bt_fullfeed.Px):
  C1 half-size shorts on stocks already in a downtrend (close < EMA20 < EMA50)
  C2 skip shorts on oversold stocks (RSI14 < 30 or within 0.5 sigma of the 20-day low)
  C3 skip shorts right after a big down day (yesterday < -2 sigma)
  C4 the self-learning model also sees the chart (scripts/bt_news_tech.py features)
  C5 skip all shorts when the market is oversold (Nifty down more than 3% over 5 days)
  C6 stop at 2.0 or 3.0 sigma instead of 2.5
An idea is accepted only if, on the development years, it ends higher, its worst fall is not higher (+1 point
allowed), it still ends higher with fills 0.1% worse, and it ends higher in BOTH halves. Accepted ideas are combined
(the combination must pass the same bar, else the best single one is kept), frozen, and run once on 2026.

Account rules as live: 2x, half the money per book, limit fills, SL-M stop, 15:15 exit, charges, per-book kill
switch, -6% month stop.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_fullfeed as FF  # noqa: E402
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_live_split as SP  # noqa: E402
import bt_news_tech as NT  # noqa: E402

DEV = ("2022-07", "2025-12")
HALVES = (("2022-07", "2023-12"), ("2024-01", "2025-12"))
TEST = ("2026-01", "2026-12")
_px: dict = {}


def chart(cache, t, d):
    k = (cache, t)
    if k not in _px:
        _px[k] = FF.Px(cache, t)
    return _px[k].tech.get(d)


def transform(books, cache_of, fn):
    out = {}
    for b, bk in books.items():
        nb = {}
        for d, orders in bk.items():
            keep = []
            for o in orders:
                tc = chart(cache_of[d], o["t"], d)
                w = fn(o, tc, d) if tc else 1.0
                if w > 0:
                    keep.append({**o, "w": w * o.get("w", 1.0)})
            nb[d] = keep
        out[b] = nb
    return out


def run(books, span, worse=0.0, stop_k=2.5):
    return FF.sim(books, first=span[0], last=span[1], worse=worse, stop_k=stop_k)


def evaluate(books, stop_k=2.5):
    return {"dev": run(books, DEV, stop_k=stop_k), "dev_worse": run(books, DEV, 0.001, stop_k),
            "h1": run(books, HALVES[0], stop_k=stop_k), "h2": run(books, HALVES[1], stop_k=stop_k)}


def passes(e, base):
    return (e["dev"]["end_rs"] > base["dev"]["end_rs"] and e["dev"]["max_dd_pct"] <= base["dev"]["max_dd_pct"] + 1.0
            and e["dev_worse"]["end_rs"] > base["dev_worse"]["end_rs"]
            and e["h1"]["end_rs"] > base["h1"]["end_rs"] and e["h2"]["end_rs"] > base["h2"]["end_rs"])


def line(name, e):
    return (f"{name:46s} dev end {e['dev']['end_rs']:>6} dd {e['dev']['max_dd_pct']:>5} | worse fills {e['dev_worse']['end_rs']:>6} "
            f"| halves {e['h1']['end_rs']:>6} {e['h2']['end_rs']:>6}")


def main():
    days, sigma, cache_of, sectors = L.load()
    FF.SIG.update(sigma)
    rule = FF.as_ff(SP.rule_book(days), cache_of)
    learner = FF.as_ff(R.replay(days, sectors), cache_of)
    learner_t = FF.as_ff(NT.replay(days, sectors, cache_of, True), cache_of)
    base_books = {"rule": rule, "learner": learner}
    nifty5 = {d: (days[d].get("nifty_tr5") or 0.0) for d in days}

    ideas = {
        "C1 half-size downtrend shorts": dict(fn=lambda o, tc, d: 0.5 if tc["trend_dn"] else 1.0),
        "C2 skip oversold shorts": dict(fn=lambda o, tc, d: 0.0 if (tc["rsi"] < -0.4 or tc["above_ll20"] < 0.5) else 1.0),
        "C3 skip shorts after a big down day": dict(fn=lambda o, tc, d: 0.0 if tc["ret1"] < -2 else 1.0),
        "C4 model also sees the chart": dict(books={"rule": rule, "learner": learner_t}),
        "C5 skip shorts when the market is oversold": dict(fn=lambda o, tc, d: 0.0 if nifty5.get(d, 0) < -0.03 else 1.0),
        "C6a stop 2.0 sigma": dict(stop_k=2.0),
        "C6b stop 3.0 sigma": dict(stop_k=3.0),
    }
    base = evaluate(base_books)
    print(line("BASELINE (live split)", base), flush=True)
    out = {"baseline": base, "ideas": {}}
    accepted = []
    for name, spec in ideas.items():
        bk = spec.get("books") or (transform(base_books, cache_of, spec["fn"]) if "fn" in spec else base_books)
        e = evaluate(bk, spec.get("stop_k", 2.5))
        ok = passes(e, base)
        out["ideas"][name] = {**e, "accepted": ok}
        print(line(name, e) + ("   ACCEPTED" if ok else ""), flush=True)
        if ok:
            accepted.append((name, spec, e))
    # stops: at most one
    stops = [a for a in accepted if "stop_k" in a[1]]
    if len(stops) > 1:
        keep = max(stops, key=lambda a: a[2]["dev"]["end_rs"])
        accepted = [a for a in accepted if "stop_k" not in a[1] or a is keep]

    def build(sel):
        bk = base_books
        if any("books" in s for _, s, _ in sel):
            bk = next(s["books"] for _, s, _ in sel if "books" in s)
        for _, s, _ in sel:
            if "fn" in s:
                bk = transform(bk, cache_of, s["fn"])
        sk = next((s["stop_k"] for _, s, _ in sel if "stop_k" in s), 2.5)
        return bk, sk

    final_names, final_books, final_stop = [], base_books, 2.5
    if accepted:
        cb, ck = build(accepted)
        ce = evaluate(cb, ck)
        print(line("COMBINED " + " + ".join(a[0][:3] for a in accepted), ce), flush=True)
        if passes(ce, base):
            final_names, final_books, final_stop = [a[0] for a in accepted], cb, ck
        else:
            best = max(accepted, key=lambda a: a[2]["dev"]["end_rs"])
            final_names = [best[0]]
            final_books, final_stop = build([best])
    out["frozen"] = final_names or ["(nothing passed: the live split as it is)"]
    print("FROZEN:", out["frozen"], flush=True)

    # the locked year, once
    test = {}
    for name, (bk, sk) in (("live split", (base_books, 2.5)), ("improved (frozen)", (final_books, final_stop))):
        for worse in (0.0, 0.001):
            r = run(bk, TEST, worse, sk)
            test[f"{name} | worse {worse}"] = r
            print(f"2026 TEST {name:20s} worse {worse:<5} {FF.fmt(r)}", flush=True)
    out["test_2026"] = test
    (FF.ROOT / "reports" / "bt_split_improve.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
