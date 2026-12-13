"""FIOS on your own computer: the signal API, a background loop that keeps sweeping GDELT, news, satellites and
prices every 30 s, the autopilot that records, locks and scores the day's list (app/signals/autopilot.py), and
the dashboard, all on one address (http://localhost:8000). Start it with `python run_fios.py` in the FIOS folder.
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import io
import logging
import os
import tarfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from app.signals import autopilot, ledger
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


def _password_ok(header: str, password: str) -> bool:
    if not header.startswith("Basic "):
        return False
    try:
        _, _, given = base64.b64decode(header[6:]).decode().partition(":")
    except Exception:  # noqa: BLE001
        return False
    return hmac.compare_digest(given.encode(), password.encode())


@app.middleware("http")
async def require_password(request: Request, call_next):
    """FIOS_PASSWORD set (a server on the internet): every page and API call needs it (any user name).
    The browser asks once and remembers it for the site."""
    password = os.getenv("FIOS_PASSWORD")
    if password and request.url.path != "/health" and request.method != "OPTIONS" \
            and not _password_ok(request.headers.get("authorization", ""), password):
        return Response("FIOS: password required", status_code=401, headers={"WWW-Authenticate": 'Basic realm="FIOS"'})
    return await call_next(request)


@app.get("/api/export")
async def export_store():
    """All of FIOS's records (ledger, learning pool, Jev answers, minute bars) as one .tar.gz, for
    `python run_fios.py --sync` on your own computer. Behind FIOS_PASSWORD on a server."""
    def build() -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            if ledger.LOCAL_DIR.exists():
                for f in sorted(ledger.LOCAL_DIR.rglob("*")):
                    if f.is_file() and not f.name.endswith(".part"):
                        tar.add(f, arcname=f.relative_to(ledger.LOCAL_DIR).as_posix())
        return buf.getvalue()
    body = await asyncio.to_thread(build)
    return Response(body, media_type="application/gzip",
                    headers={"content-disposition": 'attachment; filename="fios-store.tar.gz"'})


@app.get("/health")
async def health():
    return {"status": "ok", "service": "fios-signals"}


if (DASHBOARD / "index.html").exists():
    app.mount("/", StaticFiles(directory=DASHBOARD, html=True), name="dashboard")
else:
    @app.get("/")
    async def root():
        return {"status": "ok", "service": "fios-signals", "dashboard": "not built (scripts/build_dashboard.sh)"}
