"""Daily OHLCV (with volume) from Yahoo for every FIOS stock, Jan 2020 - today, for the qlib Alpha158 test.
Writes cache/qlib/ohlcv/<yahoo symbol>.json = {YYYY-MM-DD (IST): [open, high, low, close, volume]}."""
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "cache" / "qlib" / "ohlcv"
IST = timezone(timedelta(hours=5, minutes=30))


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    p1 = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp())
    p2 = int(time.time())
    ok = bad = 0
    with httpx.Client(timeout=30, headers={"User-Agent": "Mozilla/5.0"}) as c:
        for t, st in sorted(STOCK_BY_TICKER.items()):
            f = OUT / f"{st.yahoo}.json"
            if f.exists():
                ok += 1
                continue
            try:
                r = c.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{st.yahoo}",
                          params={"period1": p1, "period2": p2, "interval": "1d", "includePrePost": "false"})
                r.raise_for_status()
                res = r.json()["chart"]["result"][0]
                q = res["indicators"]["quote"][0]
                out = {}
                for i, ts in enumerate(res.get("timestamp") or []):
                    row = [q[k][i] for k in ("open", "high", "low", "close", "volume")]
                    if None in row or not all(isinstance(x, (int, float)) for x in row) or row[3] <= 0:
                        continue
                    out[datetime.fromtimestamp(ts, IST).strftime("%Y-%m-%d")] = [float(x) for x in row]
                f.write_text(json.dumps(out))
                ok += 1
            except Exception as e:  # noqa: BLE001
                bad += 1
                print("fail", t, type(e).__name__, flush=True)
            time.sleep(0.3)
    print(f"done ok {ok} failed {bad}")


if __name__ == "__main__":
    main()
