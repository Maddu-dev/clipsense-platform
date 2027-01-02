import asyncio
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text

from . import __version__
from .config import get_settings
from .db import SessionLocal, engine
from .logging import (
    Timer,
    configure_logging,
    correlation_id_var,
    media_id_var,
)
from .metrics import API_LATENCY, API_REQUESTS
from .routers import dashboard, jobs, media, search, uploads
from .storage import StorageService

settings = get_settings()
configure_logging()
logger = logging.getLogger(__name__)
storage = StorageService(settings)

state = {"draining": False}


DEV_ONLY_ENVIRONMENTS = {"local", "dev", "test", "development"}
DEFAULT_DEV_TOKEN = "dev-admin-token"
DEFAULT_DEV_S3_CREDENTIAL = "minioadmin"


def _validate_production_configuration() -> None:
    if settings.environment in DEV_ONLY_ENVIRONMENTS:
        return
    if settings.admin_api_token == DEFAULT_DEV_TOKEN:
        raise RuntimeError(
            "Refusing to start: ADMIN_API_TOKEN is the default development token in a "
            f"non-development environment ({settings.environment!r}). Set a strong token."
        )
    if settings.storage_backend == "s3" and (
        not settings.s3_access_key_id
        or not settings.s3_secret_access_key
        or settings.s3_access_key_id == DEFAULT_DEV_S3_CREDENTIAL
        or settings.s3_secret_access_key == DEFAULT_DEV_S3_CREDENTIAL
    ):
        raise RuntimeError(
            "Refusing to start: S3 storage is configured with missing or default "
            "development credentials in a non-development environment "
            f"({settings.environment!r}). Set S3_ACCESS_KEY_ID/S3_SECRET_ACCESS_KEY."
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    _validate_production_configuration()
    async with engine.begin() as conn:
        await conn.execute(text("SELECT 1"))
    logger.info("ClipSense API %s started (env=%s)", __version__, settings.environment)
    yield
    state["draining"] = True
    logger.info("ClipSense API draining requests")
    await asyncio.sleep(0.5)
    await engine.dispose()


app = FastAPI(
    title="ClipSense AI API",
    version=__version__,
    lifespan=lifespan,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Correlation-ID", "Idempotency-Key"],
    expose_headers=["X-Correlation-ID"],
)


@app.middleware("http")
async def observability_middleware(request: Request, call_next):
    correlation_id = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
    token = correlation_id_var.set(correlation_id)
    media_id_var.set(None)
    timer = Timer()
    path = request.url.path
    try:
        if state["draining"] and not path.startswith(("/healthz", "/readyz", "/metrics")):
            return JSONResponse(
                status_code=503,
                content={"detail": "Server is draining for an upgrade."},
                headers={"Connection": "close", "X-Correlation-ID": correlation_id},
            )
        response: Response = await call_next(request)
        elapsed = timer.elapsed_ms() / 1000.0
        route = request.scope.get("route")
        route_path = getattr(route, "path", path)
        API_REQUESTS.labels(request.method, route_path, response.status_code).inc()
        API_LATENCY.labels(request.method, route_path).observe(elapsed)
        response.headers["X-Correlation-ID"] = correlation_id
        response.headers["X-App-Version"] = __version__
        return response
    finally:
        correlation_id_var.reset(token)


app.include_router(media.router)
app.include_router(search.router)
app.include_router(uploads.router)
app.include_router(jobs.router)
app.include_router(dashboard.router)

if settings.storage_backend == "local":
    app.mount("/media", StaticFiles(directory=settings.local_storage_dir), name="media")


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    return {"status": "ok", "version": __version__, "draining": state["draining"]}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> JSONResponse:
    if state["draining"]:
        return JSONResponse(status_code=503, content={"status": "draining"})
    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Readiness check failed: database unreachable")
        return JSONResponse(status_code=503, content={"status": "database_unavailable"})
    return JSONResponse(content={"status": "ready", "version": __version__})


@app.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/api/v1/version", tags=["meta"])
async def version() -> dict:
    return {
        "app_version": __version__,
        "pipeline_version": settings.pipeline_version,
        "live_gpu_enabled": settings.live_gpu_enabled,
    }
