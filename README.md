# FIOS: India Market Monitor

A World Monitor-style live terminal for **Indian equities**. It watches world events (news, GDELT,
satellites, ships, prediction markets, military flights, fund positioning) and shows which NSE stocks
and indices an event is likely to push **up or down**, why, and how sure it is. A playbook turns the
signals into intraday trades, and a forward-test ledger scores them every day.

- Runs on your own computer: `python run_fios.py` (below). The Vercel copies (https://fios-kohl.vercel.app,
  https://fios-api-delta.vercel.app) are paused: the free plan's CPU allowance did not cover FIOS.

![India Market Monitor](docs/img/india-market-monitor.png)

## Run FIOS on your computer

Everything lives in this one folder: the program, its Python environment (`.venv`), your settings (`fios.env`),
the data (`backend/data`: signals database, and `backend/data/store`: paper record, learning pool, Jev answers,
minute bars) and the logs (`logs/`). Back up FIOS by copying the folder.

On a Mac (Terminal, in the FIOS folder):

1. Python 3.11 or newer: `brew install python@3.12` (or the installer from python.org). The Mac's built-in
   `python3` is 3.9, which is too old. Nothing else is needed: the dashboard comes pre-built.
2. `python3.12 run_fios.py`. The first start sets itself up (about a minute), writes `fios.env` and opens
   http://localhost:8000.
3. `python3.12 run_fios.py --set TYPESAFE_API_KEY <your Jev key>`; to bring your Vercel history along, also
   `--set BLOB_READ_WRITE_TOKEN <token>` once. Start again.
4. `python3.12 run_fios.py --install`: FIOS starts when you log in, restarts itself if it crashes, and macOS
   asks for your password once so the Mac wakes (or powers on) at 08:15 IST on weekdays. Use **Sleep, not
   Shut down**, keep it on the charger, and on a MacBook keep the lid open: with the lid closed (and no external
   screen) macOS sleeps whatever FIOS asks.

(Windows works too: `py run_fios.py`, same flags.)

While it runs, the autopilot (`backend/app/signals/autopilot.py`) does what the Vercel crons did, on time:
provisional list every 5 min from 08:00, lock at 08:45, learning-pool notes every 15 min, scoring and the
minute-bar archive after 16:45. FIOS keeps the computer awake on weekdays 08:00-16:45 IST only.

**When the computer was off:** nothing is lost for the trade list (it uses only the last 24 hours of news, and
GDELT keeps every 15-minute file, so a start at 08:15 rebuilds the night in about a minute). On every start FIOS
scores the days it missed and saves the price bars Yahoo still has (1-minute bars for about a week, 5-minute bars for 60 days). A day on which the computer
stays off through 08:45-15:30 has no forward-test record: such days are not rebuilt afterwards, so the record
stays a real forward test.

**The paper account (forward test):** every order FIOS locks is scored as if you had placed it, whether you
did or not, with the backtest's fills: sold at the open, a limit order only if the open reached it, the stop
filled 0.1% worse, bought back at the real 15:15 price (from the saved minute bars; until they are saved, the
close moved by the backtest's average close-to-15:15 drift), NSE charges in rupees. An order the account
cannot afford (qty 0) is scored but marked not placed. Each book is compared with what the backtest expects
per order (`reports/forward_expect.json`, from `backend/scripts/bt_forward_expect.py`): "too early" under
20 orders, then "on track", "below, within luck" or "review" (more than 2 standard errors below), plus the
kill switch. "On track" is not proof of profit: one order swings about 1.9%, so live orders alone take
years to prove a 0.1% edge; the check is there to catch FIOS breaking. The learning pool is separate and
also needs no trades from you: every candidate is scored each evening and the model refits monthly.

**Always on, even when the computer is off:** run the same FIOS on a free Oracle Cloud server
(`deploy/README.md`). Your computer then keeps a synced copy of every record in this folder and opens the
online dashboard (also from your phone, with a password).

Phone on the same Wi-Fi: `FIOS_LAN=1` and a `FIOS_PASSWORD` in `fios.env`, then open the address FIOS prints. `python run_fios.py
--status` shows whether it runs and the last locked day; `--uninstall` removes the automatic start and wake.

Developers: `backend/scripts/build_dashboard.sh` rebuilds `backend/app/dashboard` from `frontend/` (needs
Node.js); `cd frontend && npm run dev` runs the dashboard against http://localhost:8000.

## Sources (free)

| Layer | Sources | Cadence |
|---|---|---|
| News | GDELT 2.0 GKG + Events, Google News RSS, ET Markets, Mint, Business Standard, BBC, Al Jazeera, CNBC | 3-15 min |
| Markets | Yahoo Finance: indices, stocks, Brent/WTI, gold, silver, USD/INR, US yields, India VIX | 10 s (prices), 2 min |
| Satellite / physical | NASA FIRMS fires, IMF PortWatch chokepoints and port tanker flows, GDACS disasters, Open-Meteo | 30 min - 6 h |
| Intel | Polymarket odds, USGS quakes, adsb.lol military flights, CFTC positioning | 15 min |
| Judgment | Jev (TypeSafe) headline and trade checks, optional AI briefs | on refresh |

## The live strategy: SELL 1D, two books

FIOS only trades one thing: intraday shorts (MIS) on NSE stocks that the overnight and pre-open news is
likely to push down (SELL calls, headlines weighted by Jev), in calm markets (India VIX at or below this
month's re-picked percentile). Stocks a retail account can't short intraday (BSE Z-group) are never traded.
The money is split in half between two books:

- **Old rule** (`app/signals/rules.py`, re-picked on the first visit of each month from every scored day):
  the top calls by news speed, MIS market sell orders in the 09:00-09:08 pre-open auction, skipped when Nifty
  opens too far up.
- **Self-learning model** (`app/signals/limitlearn.py`): a ridge model of what is known before the open
  predicts each call's after-cost result and the opening price needed to make it worth shorting; that is
  the SELL LIMIT price for the pre-open window. Unfilled = no trade. It retrains monthly on every settled call.

Both: SL-M stop at the shown price, square off by 15:15. 2x buying power (95% of it used), half size on a
stock already in a downtrend (close < 20-day average < 50-day average), a book with no pick leaves its half idle.

**Tested like real life** (`scripts/bt_live_split.py`, the live code replayed Jul 2022-Dec 2026 with Jev on
every day's SELL news): Rs15,000 -> Rs26,800 at 2x with the -6% month stop, worst fall 15.6%, 4 of 5 years up,
still up with fills 0.1% worse. Every neighbouring setting (rule share 0.3-0.7, month stop 4-8%) ended
Rs21.7k-29.2k (`scripts/bt_live_sensitivity.py`). The downtrend half-size rule was built on 2022-24 and tested
once on 2025-26: same profit, worst fall 7.4% instead of 11.3% (`scripts/bt_meta.py`). Prices were checked
against NSE's official end-of-day data: the replay ends within Rs2 (`scripts/bt_nse_check.py`).

**Should I trade right now?** The Playbook panel's coloured box answers from the clock and the locked list:
provisional until 08:45, TRADE (place orders 09:00-09:07), LATE (by 09:30), LATE, SMALL EDGE (09:30-09:45),
TOO LATE, NO TRADE (VIX high, or nothing qualifies), or market closed with the next session's provisional list.
If nobody opened FIOS before 09:15, the list is rebuilt as it stood at 08:45 and scored from the open.

**Tested and not adopted** (each against the same rule: build on older years, test once on the newest):
a stronger calm-market filter (`bt_regime.py`), trading high-fear days (ten ideas, `bt_high_fear.py`),
news-detector wording fixes (`reports/bt_detector_fixes.json`), news that breaks during market hours
(`bt_intraday.py`, -0.16% a trade after costs), entering after the open (`bt_late_entry.py`), early exits,
technicals and a full-feed model (`bt_fullfeed.py`), a 29-input meta score (`bt_meta.py`), Microsoft qlib
Alpha158 + LightGBM (`bt_qlib.py`), BSE filings (`bt_filings.py`) and delivery % (`bt_delivery.py`). The edge is
thin: small changes move the out-of-sample result by half, so changes need a pre-set bar on unseen data.

## Real-money safeguards

- **Kill switches**: a book whose last 20 trades won fewer than 9 goes paper-only; the account down 6% since
  the 1st puts both books on paper until next month.
- **NSE holidays** (`app/signals/tradingdays.py`): no plan is recorded, scored or shown as "trade today" on a
  day NSE is shut. Built in: NSE's official 2026 list and the 2027 holidays fixed by date. When NSE publishes
  its 2027 circular (mid December), add the festival dates in the FIOS folder with
  `.venv/bin/python run_fios.py --set FIOS_HOLIDAYS 2027-03-22:Holi,2027-03-10:Id-ul-Fitr,...` and restart
  FIOS (dates are examples: use NSE's). Backstop: if
  Nifty has not printed a price by 09:30 on a day FIOS thought was open, the day is treated as closed.
- **Fail closed on missing data**: no VIX or Nifty trend reading (or one over 5 days old) blocks every trade.
- **No Jev, no trade**: without Jev's headline weights the trades are a coin flip (`scripts/bt_no_jev.py`). If
  Jev is off or has judged under 80% of the key headlines, FIOS shows no trades and says why.
- **Stops count**: a trade whose day range reached its stop is scored at the stop. Account equity, which sizes
  the next day's orders, is built from these results.
- **Your broker is the truth**: FIOS's equity is the paper result of the locked list. If you skip a trade, fill
  at a different price or add money, set `FIOS_CAPITAL` to your real balance and `FIOS_CAPITAL_SINCE` to that
  day (YYYY-MM-DD); only results after it are added.
- **Broker charges**: each order shows its real charges. Default plan 0.03% capped at Rs 20 an order (~0.106%
  a round trip); set yours with `FIOS_BROKERAGE_PCT` / `FIOS_BROKERAGE_CAP`. A flat Rs 20 an order costs ~0.6%
  on FIOS's order sizes and wipes out the edge: FIOS warns above 0.186%.

Settings (Vercel project fios-api): `FIOS_LEVERAGE` (2), `FIOS_RULE_SHARE` (0.5), `FIOS_MARGIN_USE` (0.95),
`FIOS_CAPITAL` / `FIOS_CAPITAL_SINCE`, `FIOS_HOLIDAYS`, `FIOS_BROKERAGE_PCT` / `FIOS_BROKERAGE_CAP`.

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
