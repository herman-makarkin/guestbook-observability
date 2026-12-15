import logging
import time
from contextlib import asynccontextmanager

import psycopg
import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Histogram,
    generate_latest,
)
from pydantic import BaseModel, ConfigDict
from starlette.responses import Response

from config import settings

structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer(ensure_ascii=False),
    ],
    wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
)

logger = structlog.get_logger("guestbook")

# uvicorn's plain-text access log is replaced by the request middleware below
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

# prometheus_client appends "_total", so this exposes http_requests_total
REQUEST_COUNT = Counter(
    "http_requests",
    "Total number of HTTP requests.",
    ["method", "path", "status"],
)
REQUEST_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds.",
    ["method", "path"],
)

DB_CONNECT_TIMEOUT_SECONDS = 2


def connect(timeout: int = DB_CONNECT_TIMEOUT_SECONDS):
    return psycopg.connect(settings.database_url, connect_timeout=timeout)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS messages ("
            "id SERIAL PRIMARY KEY, author TEXT, text TEXT)"
        )
    yield


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def observability_middleware(request: Request, call_next):
    """Log every request as JSON and feed the metrics."""
    started = time.perf_counter()
    response = await call_next(request)
    duration = time.perf_counter() - started

    REQUEST_COUNT.labels(
        method=request.method,
        path=request.url.path,
        status=response.status_code,
    ).inc()
    REQUEST_LATENCY.labels(
        method=request.method,
        path=request.url.path,
    ).observe(duration)

    logger.info(
        "request",
        method=request.method,
        path=request.url.path,
        status=response.status_code,
        duration_ms=round(duration * 1000, 2),
    )
    return response


class Message(BaseModel):
    author: str
    text: str


@app.get("/")
def index():
    return {"message": settings.greeting}


@app.get("/messages")
def list_messages():
    with connect() as conn:
        rows = conn.execute(
            "SELECT author, text FROM messages ORDER BY id DESC"
        ).fetchall()
    return [{"author": author, "text": text} for author, text in rows]


@app.post("/messages")
def add_message(message: Message):
    with connect() as conn:
        conn.execute(
            "INSERT INTO messages (author, text) VALUES (%s, %s)",
            (message.author, message.text),
        )
    return {"ok": True}


@app.get("/health")
def health():
    """Liveness: no dependencies, proves the process is serving."""
    return {"status": "ok"}


@app.get("/ready")
def ready():
    """Readiness: verifies PostgreSQL is reachable."""
    try:
        with connect() as conn:
            conn.execute("SELECT 1")
    except Exception as exc:  # noqa: BLE001
        logger.warning("not_ready", error=str(exc))
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "database": "down"},
        )
    return {"status": "ready", "database": "up"}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


class Alert(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = ""
    labels: dict[str, str] = {}
    annotations: dict[str, str] = {}


class AlertmanagerPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = ""
    alerts: list[Alert] = []


@app.post("/alerts/webhook")
def alerts_webhook(payload: AlertmanagerPayload):
    """Webhook target that logs incoming Alertmanager notifications."""
    logger.info(
        "alert_received",
        group_status=payload.status,
        alertnames=[a.labels.get("alertname", "unknown") for a in payload.alerts],
        alert_statuses=[a.status for a in payload.alerts],
    )
    return {"ok": True}
