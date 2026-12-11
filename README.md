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

**Should I trade right now?** The playbook answers this every time it is opened (`decision`, the coloured box
at the top of the Playbook panel), from the clock, the day's locked list and the rule: TRADE (08:45-09:15),
LATE BUT FINE (by 09:30), LATE, SMALL EDGE (09:30-09:45), TOO LATE (after 09:45), NO TRADE (VIX high, Nifty
gapped up, or no stock qualifies), or market closed with the next session's provisional list. The cutoffs
come from `scripts/bt_late_entry.py`: the morning list made +0.14%/day entered at the open, +0.11% at
09:30, about 0 by 10:00, and lost after 11:00. If nobody opened FIOS before 09:15, the list is rebuilt as it
stood at 08:45 (only news published before 08:45, yesterday's closes) and scored from the open, so a late
visit still sees the real morning list.

**A stronger calm-market filter was tested and rejected** (`scripts/bt_regime.py`). Adding S&P 500 and Nifty
previous-day moves, the VIX change, breadth and relative volume to the grid (46,656 rules) did worse out of
sample: +0.051%/day, t 1.61, regime permutation p 0.13, against +0.076%/day, t 2.01, p 0.057 for the
current filter. More conditions fitted the past, not the future.

**FIOS learns from every possible trade** (`app/signals/pool.py`, `/api/signals/learning`). At the lock it
notes every SELL call of the day (traded, blocked by a filter, cut by the top-5 limit), adds stocks that only
qualify on news after the lock, and scores them all after the close. On the first visit of each month it
re-picks the SELL rule (signal floor, top-k, VIX, Nifty gap and trend filters) on the backtest year plus every
live day scored since, the same process as `scripts/bt_walkforward.py` (reproduced exactly by
`scripts/build_pool_seed.py`: +0.076%/day out of sample, t 2.01; capped at 5 stocks +0.088%, t 2.27). Ranking
by signal strength or strength x velocity instead of news velocity was tested and lost with a 5-stock cap.

**Background learning** (`app/signals/pool.py`: `Memory`, `guard`, `learning_state`; tested in
`scripts/sim_learning.py` and `scripts/stress_learning.py`). After every close, every SELL candidate (traded
or not) updates a track record per sector. When the learner is on, the day's qualifying shorts are ranked by
news velocity x (1 + tilt), tilt = the sector's shrunk record / 0.5%, clipped to +-1. It only re-orders: it
never adds a trade, removes a filter, goes long or trades more than 5. A frozen copy (plain velocity ranking)
runs alongside on paper; the learner trades a month only if it beat the frozen copy over the last 60 scored
days, and is switched off if it falls 2.5% behind within a month. Mar-Dec 2026: learner + guard +0.103%/day
(₹15,000 -> ₹26,375 at 3x) vs frozen +0.084% (-> ₹23,609), same 9.0% worst drawdown. Learning from shuffled
results did not come close (300 runs, none matched; p < 0.004); all 27 neighbouring settings gained; the
worst 60-day stretch was 1.0% behind the frozen copy. Not proven: the gain comes from 27 days that ranked
differently (16 better, 11 worse), all in Aug-Dec.

**No strategy was found for high-fear days** (`scripts/bt_high_fear.py`, `reports/bt_high_fear.json`). On the
125 days the VIX filter keeps FIOS out (VIX above its 66th percentile), ten ideas fixed before the run were
tested: the same shorts, fewer or stronger shorts, direct exposure only, fading gap-downs and gap-ups, buying
the BUY calls, shorting only into an up-open, a long/short pair, and shorts hedged with Nifty. Nine lost money
after charges; the best (buying the 5 fastest-news BUY calls, +0.075%/day, t 0.79) is well inside what random
stock picks reach (family-wise permutation p 0.30; the best random t in 95% of 1,000 runs was 1.53). Sitting
out those days stays the rule.

**Two "fixes" to the news detector were tested and rejected** (`reports/bt_detector_fixes.json`). (1) Making
the tariff story require the US in the headline, so India-UK whisky or India-EU duty stories stop counting:
the 330 SELL candidates it removed had made +0.285% a short (t 2.59), and the 251 it added lost; walk-forward
fell to +0.069%/day (t 1.69). Tariff news about India hit exporters whoever imposed the duty. (2) Reading
"hits 3-month high / lowest since" as direction words: +0.039%/day (t 1.08). The detector stays as tested.
Both show how thin the edge is: small wording changes move the out-of-sample result by half.

## Real-money safeguards

- **NSE holidays** (`app/signals/tradingdays.py`): no plan is recorded, scored or shown as "trade today" on a
  day NSE is shut. Built in: NSE's official 2026 list and the 2027 holidays fixed by date (26 Jan, Good Friday
  26 Mar, 14 Apr). The festival dates of 2027 move every year: when NSE publishes its 2027 circular (mid
  December), add them in Vercel as `FIOS_HOLIDAYS=2027-03-22:Holi,2027-03-10:Id-ul-Fitr,...` (project
  fios-api, then redeploy). Backstop: if the Nifty has not printed a price by 09:30 on a day FIOS thought was
  open, the day is treated as closed.
- **Fail closed on missing data**: if the India VIX or the Nifty trend cannot be read, or the last reading is
  more than 5 days old, every SELL call is blocked ("no trade without the fear check"). Before, a missing VIX
  silently let trades through on what could have been a high-fear day.
- **Stops count in the track record**: a trade whose day range reached its SL-M stop is scored at the stop
  (loss = stop % + charges), not at the close. The account equity that sizes the next day's orders is built
  from these results.
- **5% margin kept free**: orders use 95% of the 3x buying power (`FIOS_MARGIN_USE`), so an open above the
  last quote does not get an order rejected for margin.
- **Your broker is the truth**: FIOS's equity is the paper result of the locked list at the official open.
  If you skip a trade, fill at a different price or add money, set `FIOS_CAPITAL` to your real balance and
  `FIOS_CAPITAL_SINCE` to that day's date (YYYY-MM-DD): only results after it are added, so nothing counts twice.
- **No Jev, no trade**: the backtest's edge comes from Jev's headline weights (without them the system's trades
  are a coin flip, t 0.27, worst day -6% vs -1.5%; `scripts/bt_no_jev.py`). If Jev is off or has judged under
  80% of the key headlines, FIOS shows no trades and says why; such days stay out of the learning pool. The
  status page shows "key headlines now X/Y".
- **Broker charges**: the plan shows each order's real charges. The backtest charges 0.136% a round trip; a
  broker charging 0.03% capped at Rs 20 an order costs 0.106%. A flat Rs 20 an order costs ~0.6% on FIOS's
  ~Rs 8,500 trades and wipes out the edge: FIOS warns above 0.186%. Set your plan in Vercel with
  `FIOS_BROKERAGE_PCT` / `FIOS_BROKERAGE_CAP` (defaults 0.03 and 20). Place orders in the 09:00-09:08 pre-open
  auction (fills at the official open the backtest uses; checked against NSE's own prices, exact match) and
  square off at 15:15 (costs ~0.05% vs the close on average; `scripts/bt_execution.py`).

## Are the forecasts honest? (`scripts/audit_models.py`, `reports/audit_models.json`)

Checked against what really happened over the past year:

| Forecast | Claims | Actually happened |
|---|---|---|
| 1-day price range (open to close) | 90% / 50% of moves inside | 90.2% / 50.1% |
| 5-day price range | 90% / 50% | 89.3% / 51.8% (after widening 8%) |
| Disaster stop (2.5 sigma) touched | ~1.9% a day | ~2.2% |
| SELL calls: chance the stock falls | 57.1% | 57.4% |
| Bullish odds | shown calibrated | raw 52-56% only came true 47-49% of the time |

News that breaks during market hours has no tradable edge after costs (`scripts/bt_intraday.py`: 1,771
fresh signals, gross ~0%, -0.16% a trade net): FIOS trades the overnight/pre-open news only.

Permutation tests (`scripts/bt_permutation.py`, 1,000 shuffled worlds each, the whole monthly re-pick
re-run in every one): news picking random stocks on the same days beat the real process 0.4% of the
time (p = 0.004); shuffled calm-market filters did as well 5.9% of the time (p = 0.059, not proven on
its own); both shuffled, p = 0.015.

## Layout

```
backend/app/signals/   engine, sources, playbook, ledger, outlook, physical, intel, router
backend/api/index.py   Vercel serverless entry (same API)
backend/scripts/       backtests and the trader simulation
frontend/              Next.js dashboard
```

**The India map** (`frontend/src/app/components/map/`) is the dashboard's default view: India's official
outline (datameet) and its neighbours (Natural Earth) as SVG, built by `frontend/scripts/build_india_geo.py`.
Each live story starts where it happens (or at the map's edge when that is off-screen, e.g. the US Fed) and
flows to the head-office cities of the stocks it moves: green lifts them, red hits them, the moving dot
shows the direction. Sea lanes, chokepoints, pipelines, ports and refineries light up when a live story is
about them. Routes are approximate and FIOS does not measure flow on them. 1h-48h windows, zoom, pan,
layers, and a 3D globe toggle.
