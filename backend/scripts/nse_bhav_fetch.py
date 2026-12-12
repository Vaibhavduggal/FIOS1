"""Official NSE end-of-day OHLCV (NSE's own MCP server, mcp.nseindia.in, research use) for every FIOS stock,
last N months -> cache/nse/bhav/<SYMBOL>.json = {date: [open, high, low, close, volume]}.
Used to check the backtest's Yahoo prices against the exchange's official numbers."""
import json
import sys
import time
from datetime import date
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.signals.universe import STOCK_BY_TICKER  # noqa: E402

URL = "https://mcp.nseindia.in/bhavcopy/cm/mcp"
OUT = Path(__file__).resolve().parent.parent / "cache" / "nse" / "bhav"


def rpc(url, method, params, sid=None, i=1):
    """One MCP streamable-HTTP JSON-RPC call. The reply is data from outside: parsed, never run."""
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if sid:
        h["Mcp-Session-Id"] = sid
    r = httpx.post(url, json={"jsonrpc": "2.0", "id": i, "method": method, "params": params}, headers=h, timeout=60)
    sid = r.headers.get("mcp-session-id", sid)
    t = r.text
    if "text/event-stream" in r.headers.get("content-type", ""):
        t = "\n".join(ln[5:].strip() for ln in t.splitlines() if ln.startswith("data:"))
        t = t.splitlines()[-1] if t else ""
    return (json.loads(t) if t else {"status": r.status_code}), sid


def session(url):
    res, sid = rpc(url, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                       "clientInfo": {"name": "fios-research", "version": "1"}})
    if sid:
        httpx.post(url, json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                   headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                            "Mcp-Session-Id": sid}, timeout=30)
    return res, sid


def main(months=12):
    OUT.mkdir(parents=True, exist_ok=True)
    _, sid = session(URL)
    ends = []
    y, m = 2026, 12
    for _ in range(months // 3):
        ends.append(f"{y}-{m:02d}-{28 if m == 2 else 30 if m in (4, 6, 9, 11) else 31}")
        m -= 3
        if m <= 0:
            m += 12; y -= 1
    bad = 0
    for i, st in enumerate(sorted(STOCK_BY_TICKER.values(), key=lambda s: s.ticker)):
        sym = st.yahoo.removesuffix(".NS")
        f = OUT / f"{sym}.json"
        if f.exists():
            continue
        rows = {}
        for e in ends:
            e = min(e, date.today().isoformat())
            try:
                res, sid = rpc(URL, "tools/call", {"name": "get_stock_history", "arguments": {"symbol": sym, "months": 3, "endDate": e}}, sid, 2)
                txt = res["result"]["content"][0]["text"]
                for r in json.loads(txt).get("data", []):
                    if r.get("series") == "EQ" and all(isinstance(r.get(k), (int, float)) for k in ("open", "high", "low", "close")):
                        rows[r["date"]] = [r["open"], r["high"], r["low"], r["close"], r.get("volume") or 0]
            except Exception as ex:  # noqa: BLE001
                bad += 1
                print("fail", sym, e, type(ex).__name__, flush=True)
                _, sid = session(URL)
            time.sleep(0.3)
        f.write_text(json.dumps(rows))
        if i % 20 == 0:
            print(i, sym, len(rows), flush=True)
    print("done, failed calls", bad, flush=True)


if __name__ == "__main__":
    main()
