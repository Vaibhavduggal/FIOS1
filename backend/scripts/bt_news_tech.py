"""News + technicals (idea from github.com/heysanjeevv/market-lab): add the stock's own chart state, known at
yesterday's close, to the self-learning SELL 1D model, and test it exactly like live (walk-forward monthly retrain,
limit fills, both books, 2x, month stop). Also: how many days have no trade, and do the new features fill them.
Features (daily bars up to D-1): trend up / down (close vs EMA20 vs EMA50), 5-day return in sigmas,
RSI14, distance below the 20-day high in sigmas."""
import json
import math
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bt_learn as L  # noqa: E402
import bt_live_replay as R  # noqa: E402
import bt_live_split as SP  # noqa: E402
import train_limit_model as T  # noqa: E402
from app.signals import limitlearn as LL  # noqa: E402

TECH = ["trend_up", "trend_dn", "ret5_sig", "rsi14", "below_hh20_sig"]
_tc: dict = {}


def tech(cache, t, d):
    k = (cache, t)
    if k not in _tc:
        px = R.prices(cache, t)
        ds = sorted(px)
        out, e20, e50, gain, loss, prev = {}, None, None, None, None, None
        closes, highs = [], []
        for x in ds:
            o, h, lo, c = px[x][:4]
            if prev is not None and e50 is not None and len(closes) >= 60:
                pc = closes[-1]
                rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 20, len(closes))]
                sig = max(st.pstdev(rets), 0.003)
                rs = gain / max(loss, 1e-12)
                out[x] = [1.0 if pc > e20 > e50 else 0.0, 1.0 if pc < e20 < e50 else 0.0,
                          max(-4, min(4, math.log(pc / closes[-6]) / sig)), 100 - 100 / (1 + rs),
                          max(-6, min(6, math.log(max(highs[-20:]) / pc) / sig))]
            if prev is not None:
                dl = c - prev
                gain = max(dl, 0) if gain is None else gain + (max(dl, 0) - gain) / 14
                loss = max(-dl, 0) if loss is None else loss + (max(-dl, 0) - loss) / 14
            e20 = c if e20 is None else e20 + 2 / 21 * (c - e20)
            e50 = c if e50 is None else e50 + 2 / 51 * (c - e50)
            closes.append(c); highs.append(h); prev = c
        _tc[k] = out
    return _tc[k].get(d)


def replay(days, sectors, cache_of, with_tech):
    """bt_live_replay.replay with optional technical features appended (after the live features, so the
    limit-price search on pre_sig is unchanged)."""
    order = sorted(days)
    dim = len(LL.BASE) + len(sectors) + len(LL.DRIVERS) + (len(TECH) if with_tech else 0)
    s = LL.Sums(dim)
    model, cur, out = None, None, {}

    def vec(x, c, d, raw):
        v = LL.vector(raw, sectors)
        if with_tech:
            v += tech(cache_of[d], c["t"], d) or [0.0, 0.0, 0.0, 50.0, 0.0]
        return v
    for d in order:
        if d[:7] != cur:
            cur = d[:7]
            model = s.fit() if s.n > 200 else None
        x = days[d]
        if model is not None and d[:7] >= R.FIRST:
            opts = []
            for c in x["cands"]:
                raw = T.raw(x, c)
                raw["pre"] = c["pre"] - c["gsig"]
                p0, g = LL.limit_gap(model, vec(x, c, d, raw), raw["pre"], c["sig"])
                if g is not None:
                    opts.append((p0, g, c))
            opts.sort(key=lambda t: -t[0])
            out[d] = [{"c": c, "g": g, "p0": p0} for p0, g, c in opts[:LL.K]]
        for c in x["cands"]:
            s.add(vec(x, c, d, T.raw(x, c)), LL.target(c["r_oc"]))
    return out


def main():
    days, sigma, cache_of, sectors = L.load()
    rb = SP.rule_book(days)
    res = {}
    trade_days = {}
    for name, wt in (("live features", False), ("+ technicals", True)):
        lb = replay(days, sectors, cache_of, wt)
        all_days = [d for d in sorted(days) if d[:7] >= R.FIRST]
        none = [d for d in all_days if not rb.get(d) and not lb.get(d)]
        trade_days[name] = {"days": len(all_days), "no_order_days": len(none), "learner_order_days": sum(1 for d in all_days if lb.get(d))}
        for label, books in (("learner only", {"learner": lb}), ("50/50 split", {"rule": rb, "learner": lb})):
            for worse in (0.0, 0.001):
                r = SP.split(books, days, sigma, cache_of, 2.0, 0.06, worse)
                k = f"{name} | {label} | fills worse {worse}"
                res[k] = {x: r[x] for x in ("end_rs", "max_dd_pct", "months_up", "median_month_pct", "worst_month_pct", "trades", "by_year_pct")}
                print(f"{k:52s} end {r['end_rs']:>6} dd {r['max_dd_pct']:>5} up {r['months_up']} med {r['median_month_pct']:>5} "
                      f"worst {r['worst_month_pct']:>6} trades {r['trades']} {r['by_year_pct']}", flush=True)
    print(json.dumps(trade_days))
    (Path(__file__).resolve().parent.parent / "reports" / "bt_news_tech.json").write_text(json.dumps({"runs": res, "days": trade_days}, indent=1))


if __name__ == "__main__":
    main()
