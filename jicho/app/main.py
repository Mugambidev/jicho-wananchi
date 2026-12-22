"""
Jicho la Wananchi — FastAPI application.

Run locally:   uvicorn app.main:app --reload        (from the jicho/ directory)
"""
from __future__ import annotations

import hmac
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import __version__
from . import repository as repo
from .config import BASE_DIR, DATA_DIR, get_settings
from .db import init_db, ping
from .logging_setup import configure_logging
from .pipeline import pipeline_running, run_pipeline_in_background
from .scheduler import build_scheduler
from .seed import seed_if_empty

log = logging.getLogger("jicho")

STATIC_DIR = BASE_DIR / "static"
TEMPLATE = BASE_DIR / "templates" / "dashboard.html"
HORIZONS = ("2027", "2030", "2035", "2045")
BILL_STATUSES = ("published", "first-reading", "second-reading", "committee", "third-reading",
                 "passed", "withdrawn")


# ── Lifecycle ──────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    await run_in_threadpool(init_db)
    await run_in_threadpool(seed_if_empty)  # instant content, no network needed

    scheduler = None
    if settings.run_scheduler and settings.environment != "test":
        scheduler = build_scheduler()
        scheduler.start()
        # First boot: populate in the background so startup/health checks aren't blocked.
        if settings.run_pipeline_on_empty_db and not await run_in_threadpool(repo.last_runs):
            run_pipeline_in_background()
    log.info("Jicho la Wananchi %s started (%s)", __version__, settings.environment)
    yield
    if scheduler:
        scheduler.shutdown(wait=False)


app = FastAPI(
    title="Jicho la Wananchi API",
    description="Kenya civic tracker: bills, gazette notices and executive actions, in plain language.",
    version=__version__,
    lifespan=lifespan,
)

_settings = get_settings()
app.add_middleware(GZipMiddleware, minimum_size=1024)
if _settings.cors_origins:
    app.add_middleware(CORSMiddleware, allow_origins=_settings.cors_origins,
                       allow_methods=["GET"], allow_headers=["*"])
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

CSP = (
    "default-src 'self'; "
    "style-src 'self' https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; "
    "img-src 'self' data:; "
    "script-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        log.exception("Unhandled error", extra={"request_id": request_id, "path": request.url.path})
        response = JSONResponse({"detail": "Internal server error", "request_id": request_id},
                                status_code=500)
    duration_ms = round((time.perf_counter() - start) * 1000, 1)

    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers.setdefault("Content-Security-Policy", CSP)
    if get_settings().environment == "production":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

    if request.url.path not in ("/api/health", "/api/ready"):
        log.info("%s %s %s %sms", request.method, request.url.path, response.status_code, duration_ms,
                 extra={"request_id": request_id, "method": request.method, "path": request.url.path,
                        "status": response.status_code, "duration_ms": duration_ms})
    return response


def cacheable(response: Response) -> None:
    """Public GET data changes at most nightly; let browsers/CDNs absorb repeat traffic."""
    s = get_settings().api_cache_seconds
    response.headers["Cache-Control"] = f"public, max-age={s}, stale-while-revalidate={s * 5}"


# ── Helpers ────────────────────────────────────────────────────────────────────

def days_to_election() -> int:
    today = datetime.now(ZoneInfo(get_settings().timezone)).date()
    return max(0, (get_settings().election_date - today).days)


def parse_key_facts(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    facts = []
    for item in data:  # accepts both ["..."] and legacy [{"fact": "..."}]
        if isinstance(item, dict):
            item = item.get("fact")
        if isinstance(item, str) and item.strip():
            facts.append(item.strip())
    return facts


def _public_bill(b: dict) -> dict:
    b = dict(b)
    b["key_facts_list"] = parse_key_facts(b.get("key_facts"))
    for internal in ("content_hash", "summary_attempts", "summary_error"):
        b.pop(internal, None)
    return b


def _public_item(d: dict) -> dict:
    d = dict(d)
    for internal in ("content_hash", "summary_attempts", "summary_error"):
        d.pop(internal, None)
    return d


@lru_cache
def _load_json(name: str) -> dict:
    path = DATA_DIR / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def require_admin(authorization: str | None = Header(None),
                  x_admin_secret: str | None = Header(None)) -> None:
    expected = get_settings().admin_secret
    if not expected:
        raise HTTPException(503, "Admin endpoints disabled: ADMIN_SECRET is not configured")
    supplied = x_admin_secret or ""
    if authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    if not supplied or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(401, "Invalid or missing admin credentials",
                            headers={"WWW-Authenticate": "Bearer"})


# ── Dashboard ──────────────────────────────────────────────────────────────────

@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
async def dashboard():
    return FileResponse(TEMPLATE, media_type="text/html",
                        headers={"Cache-Control": "public, max-age=300"})


# ── Public API ─────────────────────────────────────────────────────────────────

@app.get("/api/stats", tags=["public"])
def get_stats(response: Response):
    cacheable(response)
    counts = repo.count_bills_by_status()
    return {
        "days_to_election": days_to_election(),
        "election_date": get_settings().election_date.isoformat(),
        "bills": {
            "total": sum(counts.values()),
            "passed": counts.get("passed", 0),
            "published": counts.get("published", 0),
            "committee": counts.get("committee", 0),
            "first_reading": counts.get("first-reading", 0),
            "second_reading": counts.get("second-reading", 0),
            "third_reading": counts.get("third-reading", 0),
            "withdrawn": counts.get("withdrawn", 0),
        },
        "sectors": repo.count_bills_by_sector(),
        "last_updated": repo.last_runs(),
        "generated_at": datetime.now(UTC).isoformat(),
    }


@app.get("/api/bills", tags=["public"])
def get_bills(
    response: Response,
    status: Literal[BILL_STATUSES] | None = Query(None, description="Filter by status"),  # type: ignore[valid-type]
    sector: str | None = Query(None, max_length=32, description="Filter by sector"),
    q: str | None = Query(None, max_length=100, description="Search title, summaries and text"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    cacheable(response)
    rows, total = repo.list_bills(status=status, sector=sector, q=q, limit=limit, offset=offset)
    return {"bills": [_public_bill(b) for b in rows], "count": len(rows), "total": total,
            "limit": limit, "offset": offset}


@app.get("/api/bills/{bill_id}", tags=["public"])
def get_bill(bill_id: str, response: Response):
    bill = repo.get_bill(bill_id)
    if not bill:
        raise HTTPException(404, "Bill not found")
    cacheable(response)
    return _public_bill(bill)


@app.get("/api/gazette", tags=["public"])
def get_gazette(response: Response, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    cacheable(response)
    notices = [_public_item(n) for n in repo.list_gazette(limit, offset)]
    return {"notices": notices, "count": len(notices)}


@app.get("/api/executive", tags=["public"])
def get_executive_actions(response: Response, limit: int = Query(30, ge=1, le=100),
                          offset: int = Query(0, ge=0)):
    cacheable(response)
    actions = [_public_item(a) for a in repo.list_executive(limit, offset)]
    return {"actions": actions, "count": len(actions)}


@app.get("/api/parliament/mps", tags=["public"])
def get_mps(response: Response, limit: int = Query(100, ge=1, le=350), offset: int = Query(0, ge=0)):
    cacheable(response)
    mps = repo.list_mps(limit, offset)
    return {"mps": mps, "count": len(mps)}


@app.get("/api/projections/{horizon}", tags=["public"])
def get_projections(horizon: str, response: Response):
    if horizon not in HORIZONS:
        raise HTTPException(400, f"Horizon must be one of {', '.join(HORIZONS)}")
    cacheable(response)
    return _load_json("projections.json").get(horizon, {"horizon": horizon, "rows": []})


@app.get("/api/scorecard", tags=["public"])
def get_scorecard(response: Response):
    cacheable(response)
    data = dict(_load_json("scorecard.json")) or {"leaders": [], "methodology": ""}
    data["days_to_election"] = days_to_election()
    return data


# ── Operations ─────────────────────────────────────────────────────────────────

@app.api_route("/api/health", methods=["GET", "HEAD"], tags=["ops"])
def health():
    """Liveness: the process is up."""
    return {"status": "ok", "version": __version__, "time": datetime.now(UTC).isoformat()}


@app.get("/api/ready", tags=["ops"])
def ready():
    """Readiness: the database answers."""
    try:
        ping()
    except Exception as exc:
        log.error("Readiness check failed: %s", exc)
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}


@app.post("/api/admin/run-pipeline", tags=["admin"], status_code=202,
          dependencies=[Depends(require_admin)])
def run_pipeline_manual():
    """Trigger scrape + summarise. Auth: `Authorization: Bearer <ADMIN_SECRET>`."""
    if pipeline_running():
        raise HTTPException(409, "Pipeline is already running")
    run_pipeline_in_background()
    return {"status": "started"}


@app.get("/api/admin/status", tags=["admin"], dependencies=[Depends(require_admin)])
def admin_status():
    settings = get_settings()
    return {
        "pipeline_running": pipeline_running(),
        "last_runs": repo.last_runs(),
        "summariser_enabled": settings.summariser_enabled,
        "summariser_model": settings.summariser_model,
        "database": "sqlite" if settings.is_sqlite else "postgresql",
        "counts": {k: repo.count_items(k) for k in ("bills", "gazette", "executive")},
    }
