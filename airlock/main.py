"""Airlock web service: API and the demo page, served from one origin."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse

from .core import db

WEB = Path(__file__).parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.migrate()
    yield


app = FastAPI(title="Airlock", version="0.1.0", lifespan=lifespan)


@app.get("/healthz")
def healthz() -> JSONResponse:
    try:
        with db.tx() as conn:
            conn.execute("select 1")
        return JSONResponse({"ok": True, "db": "up"})
    except Exception as e:  # report, never crash the health check
        return JSONResponse({"ok": False, "db": "down", "error": type(e).__name__}, status_code=503)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB / "index.html")
