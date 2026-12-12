"""Daily delivery % from Tapetide's MCP server (personal research; needs TAPETIDE_TOKEN in the environment,
never in the repo) for FIOS's most-traded stocks, mid-2022 to now -> cache/tapetide/deliv/<SYMBOL>.json
= {date: [close, volume, delivery_pct]}.

The free plan allows 100 tool calls a day and each call returns about 85 sessions, so this fetches in
windows walking back in time, resumes where it stopped and stops at --max-calls. Tapetide's terms allow
use of downloaded data only while the account's plan is active: delete cache/tapetide when it ends."""
import argparse
import json
import os
import time
from datetime import date, timedelta
from pathlib import Path

import httpx

URL = "https://mcp.tapetide.com/mcp"
OUT = Path(__file__).resolve().parent.parent / "cache" / "tapetide" / "deliv"
START = "2022-05-15"   # 20 sessions of history before the first backtest month (Jul 2022)
WINDOW = 118           # calendar days per call, about 80 sessions: under the ~85-bar response budget


def _headers(sid=None):
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
         "Authorization": f"Bearer {os.environ['TAPETIDE_TOKEN']}", "User-Agent": "fios-research/1"}
    if sid:
        h["Mcp-Session-Id"] = sid
    return h


def rpc(method, params, sid=None, i=1):
    """One JSON-RPC call. The reply is outside data: parsed as JSON, never run."""
    r = httpx.post(URL, json={"jsonrpc": "2.0", "id": i, "method": method, "params": params},
                   headers=_headers(sid), timeout=90)
    sid = r.headers.get("mcp-session-id", sid)
    t = r.text
    if "text/event-stream" in r.headers.get("content-type", ""):
        t = "\n".join(ln[5:].strip() for ln in t.splitlines() if ln.startswith("data:"))
        t = t.splitlines()[-1] if t else ""
    return json.loads(t), sid


def session():
    _, sid = rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                "clientInfo": {"name": "fios-research", "version": "1"}})
    if sid:
        httpx.post(URL, json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=_headers(sid), timeout=30)
    return sid


def main(symbols, max_calls):
    OUT.mkdir(parents=True, exist_ok=True)
    sid, calls = session(), 0
    for sym in symbols:
        f = OUT / f"{sym}.json"
        st = json.loads(f.read_text()) if f.exists() else {"rows": {}, "next_end": "2026-12-11", "done": False}
        while not st["done"]:
            if calls >= max_calls:
                f.write_text(json.dumps(st))
                print(f"stopped at {calls} calls; resume later", flush=True)
                return
            end = st["next_end"]
            res, sid = rpc("tools/call", {"name": "get_price_history",
                                          "arguments": {"symbol": sym, "days": WINDOW, "end_date": end}}, sid, 2)
            calls += 1
            if "error" in res or res.get("result", {}).get("isError"):
                msg = json.dumps(res)[:300]
                print("error", sym, end, msg, flush=True)
                if "limit" in msg.lower() or "quota" in msg.lower():
                    f.write_text(json.dumps(st))
                    return
                st["done"] = True
                break
            data = json.loads(res["result"]["content"][0]["text"]).get("data", [])
            for r in data:
                if isinstance(r.get("close"), (int, float)):
                    st["rows"][r["date"]] = [r["close"], r.get("volume"), r.get("delivery_pct")]
            first = min((r["date"] for r in data), default=None)
            if not first or first <= START:
                st["done"] = True
            else:
                st["next_end"] = (date.fromisoformat(first) - timedelta(days=1)).isoformat()
            f.write_text(json.dumps(st))
            time.sleep(1.0)
        print(sym, "done", len(st["rows"]), "days, calls so far", calls, flush=True)
    print("all done, calls", calls, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-calls", type=int, default=90)
    ap.add_argument("symbols", nargs="+")
    a = ap.parse_args()
    main(a.symbols, a.max_calls)
