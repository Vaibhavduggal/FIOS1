"""FIOS on your own computer: the signal API, a background loop that keeps sweeping GDELT, news, satellites and
prices every 30 s, the autopilot that records, locks and scores the day's list (app/signals/autopilot.py), and
the dashboard, all on one address (http://localhost:8000). Start it with `python run_fios.py` in the FIOS folder.
"""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.signals import autopilot
from app.signals.router import router as signals_router
from app.signals.runner import get_runner

DASHBOARD = Path(__file__).resolve().parent / "dashboard"  # static build of frontend/ (scripts/build_dashboard.sh)

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    background = os.getenv("SIGNALS_SERVERLESS") != "1"
    pilot = None
    if background:
        get_runner().start()
        if os.getenv("FIOS_AUTOPILOT", "1") == "1":
            pilot = asyncio.create_task(autopilot.run_forever())
    yield
    if pilot:
        pilot.cancel()
    if background:
        await get_runner().stop()


app = FastAPI(title="FIOS India Market Monitor API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(signals_router, prefix="/api")


@app.get("/health")
async def health():
    return {"status": "ok", "service": "fios-signals"}


if (DASHBOARD / "index.html").exists():
    app.mount("/", StaticFiles(directory=DASHBOARD, html=True), name="dashboard")
else:
    @app.get("/")
    async def root():
        return {"status": "ok", "service": "fios-signals", "dashboard": "not built (scripts/build_dashboard.sh)"}
