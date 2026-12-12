"""Hourly bars from Yahoo (60m, last 730 days) for every FIOS stock + Nifty.
cache/qlib/h60/<yahoo>.json = {"YYYY-MM-DD": [[HH:MM IST, open, high, low, close], ...]}."""
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "cache" / "qlib" / "h60"
IST = timezone(timedelta(hours=5, minutes=30))


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    syms = sorted({s.yahoo for s in STOCK_BY_TICKER.values()} | {"^NSEI"})
    bad = 0
    with httpx.Client(timeout=40, headers={"User-Agent": "Mozilla/5.0"}) as c:
        for y in syms:
            f = OUT / f"{y.replace('^', '_')}.json"
            if f.exists():
                continue
            try:
                r = c.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{y}", params={"range": "730d", "interval": "60m"})
                r.raise_for_status()
                res = r.json()["chart"]["result"][0]
                q = res["indicators"]["quote"][0]
                out = {}
                for i, ts in enumerate(res.get("timestamp") or []):
                    row = [q[k][i] for k in ("open", "high", "low", "close")]
                    if None in row or not all(isinstance(x, (int, float)) for x in row):
                        continue
                    t = datetime.fromtimestamp(ts, IST)
                    out.setdefault(t.strftime("%Y-%m-%d"), []).append([t.strftime("%H:%M")] + [float(x) for x in row])
                f.write_text(json.dumps(out))
            except Exception as e:  # noqa: BLE001
                bad += 1
                print("fail", y, type(e).__name__, flush=True)
            time.sleep(0.3)
    print("done, failed", bad, flush=True)


if __name__ == "__main__":
    main()
