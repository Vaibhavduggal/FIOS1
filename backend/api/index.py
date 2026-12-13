"""Serverless entrypoint (Vercel): only the India Market Monitor signal API.

No Postgres/Redis/scheduler here - the signal engine is self-contained
(SQLite in /tmp) and refreshes itself on request when the snapshot is stale.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("SIGNALS_SERVERLESS", "1")
os.environ.setdefault("SIGNALS_DB_PATH", "/tmp/signals.db")
os.environ.setdefault("FIOS_LEDGER_DIR", "/tmp/fios_store")  # only used without a Blob token

from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from app.signals.router import router as signals_router  # noqa: E402

app = FastAPI(title="FIOS India Market Monitor API")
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
