# FIOS — Financial Intelligence Operating System

Privacy-first, self-hostable B2B financial-intelligence platform for Indian equities.

## India Market Monitor (real-time signals)

A World Monitor-style live terminal for **Indian equities**: it watches the world and tells you which
NSE stocks and indices an event is likely to push **up or down**, why, and how sure it is.

![India Market Monitor](docs/img/india-market-monitor.png)

**Run it**

```bash
cd backend && pip install -r requirements.txt && ENABLE_SCHEDULER=false uvicorn app.main:app --port 8000
cd frontend && npm ci --legacy-peer-deps && NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
```

No database or API key is needed. The engine starts with the API and keeps a SQLite file in `backend/data/`.

**Free data, refreshed every few minutes**

| Source | What | Cadence |
|---|---|---|
| GDELT 2.0 GKG | every news article worldwide, with themes, locations and tone | 15 min |
| GDELT 2.0 Events | conflict/protest events with coordinates (map layer) | 15 min |
| Google News RSS | India-market, RBI/SEBI/PIB, crude, rupee, geopolitics queries | 3 min |
| Yahoo Finance | Nifty/sector indices, stocks, Brent, USD/INR, gold, US yields | 2 min |
| X (optional, paid) | official accounts (PIB, RBI, SEBI, ministries, Trump) | 10 min |

**How a signal is made** (`backend/app/signals/`)

1. `drivers.py`: a curated map of 30 market drivers (crude, rupee, RBI, India–Pakistan, Red Sea,
   US tariffs, monsoon, heatwave, SEBI F&O rules…) → which sectors/stocks move and why, plus
   second-order chains (Red Sea attack → crude ↑ → OMCs ↓). The AI never invents these links.
2. `engine.py`: detects drivers and company news in each report, clusters them into live events,
   and scores **intensity** (recency × source quality × corroboration) and **confidence** (measured
   factors, never an AI-made number).
3. `market.py`: each stock's 1-year **beta** to the driver's proxy (e.g. BPCL vs Brent) confirms
   or flags the link and gives an **implied move** from today's real proxy move. It also checks how the
   stock actually moved since the event ("confirming ✓ / against ✗").

**API**: `GET /api/signals/snapshot` · `POST /api/signals/analyze` (paste any tweet/statement) ·
`GET /api/signals/simulate?driver=crude_oil&move=5` · `GET /api/signals/stock/{ticker}` · `GET /api/signals/drivers`

Decision support only. This is not investment advice.

## Architecture

```
User → FastAPI Backend → Intelligence Pipeline → Events → Portfolio Impact Engine
                    ↓                          ↑
             PostgreSQL (pgvector) ← Evidence from RSS/API/Scrapers
                    ↓
    Auth (JWT) → Tenant Isolation → Audit Log → Results
```

## Quick Start

```bash
cp .env.example .env  # Edit secrets
docker compose up -d   # Start Postgres + Redis
pip install -e "backend/[dev]"
cd backend
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

See [QUICKSTART.md](docs/QUICKSTART.md) for full setup.

## Key Features

- **Portfolio Impact**: Upload CSV portfolios → get event-driven exposure classification
- **6 Exposure Levels**: DIRECTLY_AFFECTED, INDIRECTLY_AFFECTED, POSSIBLE_BENEFICIARY, POSSIBLE_NEGATIVE_EXPOSURE, UNCERTAIN, NO_MATERIAL_EVIDENCE
- **AI Pipeline**: Event classification + entity extraction + impact reasoning + validation
- **Evidence Grounding**: Every claim cites sources; citations validated against DB
- **Tenant Isolation**: All data scoped by tenant_id at query level
- **Privacy First**: No PII collection; local embeddings; customer mode uses self-hosted LLM
- **Audit Trail**: All portfolio operations logged to audit_logs table

## Models

See [docs/MODEL_STRATEGY.md](docs/MODEL_STRATEGY.md) and [docs/MODEL_EVALUATION.md](docs/MODEL_EVALUATION.md).

## License

FIOS is proprietary. Dependencies include Apache 2.0 (Qwen, sentence-transformers), MIT (bge-m3, GLiNER), and AGPLv3 (WorldMonitor, OpenBB — accessed via REST only, no code linkage).
