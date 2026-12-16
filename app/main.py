import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.db import (
    RESERVED_NOTE_IDS,
    DbTarget,
    cleanup_expired_notes,
    consume_note,
    create_note,
    get_db_target,
    init_db,
    note_exists,
)
from app.ratelimit import SlidingWindowLimiter, get_client_ip

logger = logging.getLogger("ashnote")

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PAYLOAD_BYTES = MAX_FILE_BYTES + 4096
MIN_TTL_SECONDS = 60
MAX_TTL_SECONDS = 7 * 24 * 60 * 60
DEFAULT_TTL_SECONDS = 3600
MIN_VIEWS = 1
MAX_VIEWS = 100
DEFAULT_VIEWS = 1

DEFAULT_CLEANUP_INTERVAL_SECONDS = 300
DEFAULT_CREATE_LIMIT = 20
DEFAULT_CREATE_WINDOW_SECONDS = 600
DEFAULT_READ_LIMIT = 60
DEFAULT_READ_WINDOW_SECONDS = 60

STATIC_DIR = Path(__file__).resolve().parent / "static"
NO_STORE_HEADERS = {"Cache-Control": "no-store"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return int(raw)


async def _cleanup_loop(db_target: DbTarget, interval_seconds: int) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await asyncio.to_thread(cleanup_expired_notes, db_target)
        except Exception:
            logger.exception("Cleanup job failed")


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    db_target = get_db_target()
    init_db(db_target)

    app_instance.state.create_limiter = SlidingWindowLimiter(
        max_requests=_env_int("ASHNOTE_CREATE_LIMIT", DEFAULT_CREATE_LIMIT),
        window_seconds=_env_int("ASHNOTE_CREATE_WINDOW_SECONDS", DEFAULT_CREATE_WINDOW_SECONDS),
    )
    app_instance.state.read_limiter = SlidingWindowLimiter(
        max_requests=_env_int("ASHNOTE_READ_LIMIT", DEFAULT_READ_LIMIT),
        window_seconds=_env_int("ASHNOTE_READ_WINDOW_SECONDS", DEFAULT_READ_WINDOW_SECONDS),
    )

    cleanup_interval = _env_int(
        "ASHNOTE_CLEANUP_INTERVAL_SECONDS", DEFAULT_CLEANUP_INTERVAL_SECONDS
    )
    cleanup_task = asyncio.create_task(_cleanup_loop(db_target, cleanup_interval))
    try:
        yield
    finally:
        cleanup_task.cancel()
        try:
            await cleanup_task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="Ashnote", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


def _not_found_html() -> HTMLResponse:
    html = (STATIC_DIR / "404.html").read_text(encoding="utf-8")
    return HTMLResponse(content=html, status_code=404, headers=NO_STORE_HEADERS)


def _not_found_api() -> JSONResponse:
    return JSONResponse(
        content={"detail": "Not found"},
        status_code=404,
        headers=NO_STORE_HEADERS,
    )


def _enforce_rate_limit(request: Request, limiter: SlidingWindowLimiter | None) -> JSONResponse | None:
    if limiter is None:
        return None
    allowed, retry_after = limiter.allow(get_client_ip(request))
    if allowed:
        return None
    return JSONResponse(
        content={"detail": "Too many requests. Please try again later."},
        status_code=429,
        headers={**NO_STORE_HEADERS, "Retry-After": str(retry_after)},
    )


@app.get("/health")
def health() -> dict[str, str]:
    """Return service health status."""
    return {"status": "ok"}


@app.get("/")
def index() -> FileResponse:
    """Serve the note creation page."""
    return FileResponse(STATIC_DIR / "index.html", headers=NO_STORE_HEADERS)


@app.post("/api/notes")
async def api_create_note(
    request: Request,
    ttl_seconds: int = Query(DEFAULT_TTL_SECONDS, ge=MIN_TTL_SECONDS, le=MAX_TTL_SECONDS),
    max_views: int = Query(DEFAULT_VIEWS, ge=MIN_VIEWS, le=MAX_VIEWS),
) -> JSONResponse:
    """Store an encrypted note payload with time and view limits."""
    limited = _enforce_rate_limit(request, getattr(request.app.state, "create_limiter", None))
    if limited is not None:
        return limited

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > MAX_PAYLOAD_BYTES:
                raise HTTPException(status_code=413, detail="Payload too large")
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid Content-Length")

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_PAYLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Payload too large")
        chunks.append(chunk)

    ciphertext = b"".join(chunks)
    if not ciphertext:
        raise HTTPException(status_code=400, detail="Payload cannot be empty")

    now = int(time.time())
    expires_at = now + ttl_seconds
    note_id = create_note(get_db_target(), ciphertext, expires_at, max_views, now=now)
    return JSONResponse(
        content={"id": note_id, "expires_at": expires_at, "max_views": max_views},
        status_code=201,
        headers=NO_STORE_HEADERS,
    )


@app.post("/api/notes/{note_id}/consume")
def api_consume_note(note_id: str, request: Request) -> Response:
    """Atomically consume one view of a note and return its encrypted bytes."""
    limited = _enforce_rate_limit(request, getattr(request.app.state, "read_limiter", None))
    if limited is not None:
        return limited

    result = consume_note(get_db_target(), note_id)
    if result is None:
        return _not_found_api()

    ciphertext, views_remaining = result
    return Response(
        content=ciphertext,
        media_type="application/octet-stream",
        headers={
            **NO_STORE_HEADERS,
            "X-Views-Remaining": str(views_remaining),
        },
    )


@app.get("/n/{note_id}")
@app.get("/{note_id}")
def reveal_page(note_id: str, request: Request) -> Response:
    """Serve the reveal page if active, or the uniform 404 page."""
    if note_id.lower() in RESERVED_NOTE_IDS:
        return _not_found_html()
    limited = _enforce_rate_limit(request, getattr(request.app.state, "read_limiter", None))
    if limited is not None:
        return limited
    if not note_exists(get_db_target(), note_id):
        return _not_found_html()
    return FileResponse(STATIC_DIR / "reveal.html", headers=NO_STORE_HEADERS)
