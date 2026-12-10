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

## How honest are the signals?

Everything is chosen on the first two thirds of a replayed year and judged once on the unseen last
third (`backend/scripts/bt_*.py`). Stocks a retail account can't trade intraday (BSE Z-group /
trade-to-trade, e.g. SpiceJet) are excluded. Current status (Dec 2026):

- **SELL 1D** (all FIOS SELL calls, vs Nifty): positive on unseen days but **not statistically proven**
  after realistic costs, so the playbook marks it *paper trade only*.
- BUY 1D, BUY 5D, SELL 5D and the commodity calls: no proven edge.
- `scripts/trader_sim.py` replays the playbook as a ₹10-20k account with full Indian intraday charges;
  `scripts/bt_surprise.py` checks whether an edge is news skill or one stock's drift.

## Layout

```
backend/app/signals/   engine, sources, playbook, ledger, outlook, physical, intel, router
backend/api/index.py   Vercel serverless entry (same API)
backend/scripts/       backtests and the trader simulation
frontend/              Next.js dashboard
```
