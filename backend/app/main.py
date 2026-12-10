"""Local / long-running server: the same signal API as the Vercel deployment (api/index.py), plus a
background loop that keeps sweeping GDELT, news, satellites and prices every 30 s.

    cd backend && pip install -r requirements.txt && uvicorn app.main:app --port 8000
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.signals.router import router as signals_router
from app.signals.runner import get_runner

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    background = os.getenv("SIGNALS_SERVERLESS") != "1"
    if background:
        get_runner().start()
    yield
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


@app.get("/")
@app.get("/health")
async def health():
    return {"status": "ok", "service": "fios-signals"}
