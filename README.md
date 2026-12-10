# FIOS: India Market Monitor

A World Monitor-style live terminal for **Indian equities**. It watches world events (news, GDELT,
satellites, ships, prediction markets, military flights, fund positioning) and shows which NSE stocks
and indices an event is likely to push **up or down**, why, and how sure it is. A playbook turns the
signals into intraday trades, and a forward-test ledger scores them every day.

- Dashboard: https://fios-kohl.vercel.app
- API: https://fios-api-delta.vercel.app/api/signals/status

![India Market Monitor](docs/img/india-market-monitor.png)

## Run it locally

```bash
cd backend && pip install -r requirements.txt && uvicorn app.main:app --port 8000
cd frontend && npm ci --legacy-peer-deps && NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
```

No database is needed (SQLite in `backend/data/`). Optional keys: `TYPESAFE_API_KEY` (Jev),
`OPENROUTER_API_KEY` (AI briefs), `X_BEARER_TOKEN`, `BLOB_READ_WRITE_TOKEN` (ledger storage).

## Sources (free)

| Layer | Sources | Cadence |
|---|---|---|
| News | GDELT 2.0 GKG + Events, Google News RSS, ET Markets, Mint, Business Standard, BBC, Al Jazeera, CNBC | 3-15 min |
| Markets | Yahoo Finance: indices, stocks, Brent/WTI, gold, silver, USD/INR, US yields, India VIX | 10 s (prices), 2 min |
| Satellite / physical | NASA FIRMS fires, IMF PortWatch chokepoints and port tanker flows, GDACS disasters, Open-Meteo | 30 min - 6 h |
| Intel | Polymarket odds, USGS quakes, adsb.lol military flights, CFTC positioning | 15 min |
| Judgment | Jev (TypeSafe) headline and trade checks, optional AI briefs | on refresh |

## The trading rule (walk-forward tested)

**SELL 1D**: FIOS's news SELL calls (headlines weighted by Jev), the 5 with the fastest-spreading news,
shorted intraday at the open and squared off by 15:15 with a 2.5-sigma disaster stop, **only in calm
markets**: India VIX at or below its 66th percentile of the past year, and not when Nifty opens more than
0.3% up. Stocks a retail account can't short intraday (BSE Z-group, e.g. SpiceJet) are never traded.

Record from a monthly walk-forward (Mar-Dec 2026; each month traded with the rule picked on earlier
months only), plain shorts after full Indian intraday charges: 246 trades, 57% winners, +0.24% a trade,
t = 2.27, traded 61 of 190 days, no losing month. A ₹15,000 account at 3x, compounding, went to about
₹21,400 (`scripts/bt_walkforward.py`, `scripts/trader_sim.py`). The playbook sizes orders from the
account's current equity (₹15,000 + closed-trade P&L in the forward-test ledger).

## Layout

```
backend/app/signals/   engine, sources, playbook, ledger, outlook, physical, intel, router
backend/api/index.py   Vercel serverless entry (same API)
backend/scripts/       backtests and the trader simulation
frontend/              Next.js dashboard
```
