import asyncio
import logging
import signal
import uuid
from datetime import datetime, timezone
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import select
from app.config import get_settings
from app.db import SessionLocal
from app.jobs import (
    fail_attempt,
    heartbeat,
    reconcile_jobs,
    release_job_lease,
    try_lease_job,
)
from app.logging import (
    attempt_id_var,
    configure_logging,
    job_id_var,
    media_id_var,
)
from app.metrics import (
    ACTIVE_JOBS,
    GPU_AVAILABLE,
    GPU_MEMORY_USED_MB,
    GPU_UTILIZATION,
    JOB_OUTCOMES,
    MODEL_LOAD_TIME,
    OLDEST_JOB_AGE,
    QUEUE_DEPTH,
    WORKER_DRAINING,
)
from app.models import ProcessingJob, WorkerHeartbeat
from app.queue import JobQueue
from worker.pipeline import Pipeline, ShutdownRequested

logger = logging.getLogger(__name__)
settings = get_settings()

worker_state = {
    "ready": False,
    "draining": False,
    "active_job_id": None,
    "current_stage": None,
    "model_load_ms": None,
    "gpu": {
        "gpu_available": False,
        "gpu_name": None,
        "gpu_utilization_pct": None,
        "gpu_memory_used_mb": None,
        "gpu_memory_total_mb": None,
    },
}


def detect_gpu() -> dict:
    if settings.worker_mode == "mock":
        return {
            "gpu_available": False,
            "gpu_name": "mock-cpu",
            "gpu_utilization_pct": 0.0,
            "gpu_memory_used_mb": 0.0,
            "gpu_memory_total_mb": 0.0,
        }
    try:
        import pynvml  # type: ignore

        pynvml.nvmlInit()
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        name = pynvml.nvmlDeviceGetName(handle)
        if isinstance(name, bytes):
            name = name.decode()
        util = pynvml.nvmlDeviceGetUtilizationRates(handle).gpu
        mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
        return {
            "gpu_available": True,
            "gpu_name": name,
            "gpu_utilization_pct": float(util),
            "gpu_memory_used_mb": round(mem.used / (1024 * 1024), 1),
            "gpu_memory_total_mb": round(mem.total / (1024 * 1024), 1),
        }
    except Exception:
        return {
            "gpu_available": False,
            "gpu_name": None,
            "gpu_utilization_pct": None,
            "gpu_memory_used_mb": None,
            "gpu_memory_total_mb": None,
        }


class WorkerRunner:
    def __init__(self) -> None:
        self.queue = JobQueue.from_url(settings.resolved_redis_url)
        self.pipeline = Pipeline(settings)
        self.stop_event = asyncio.Event()

    def request_shutdown(self) -> None:
        if not worker_state["draining"]:
            logger.info("Worker %s received shutdown signal; draining active work", settings.worker_id)
        worker_state["draining"] = True
        WORKER_DRAINING.set(1)

    async def heartbeat_loop(self, job_id: uuid.UUID, attempt_id: uuid.UUID) -> None:
        while not self.stop_event.is_set():
            await asyncio.sleep(settings.heartbeat_seconds)
            async with SessionLocal() as db:
                ok = await heartbeat(db, job_id, settings.worker_id, settings.lease_seconds)
                if not ok:
                    logger.warning("Lost lease on job %s", job_id)
                    return

    async def reconcile_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                async with SessionLocal() as db:
                    stats = await reconcile_jobs(db)
                for stale_id in stats.get("stale_job_ids", []):  # type: ignore[union-attr]
                    await self.queue.remove_from_processing_lists(stale_id)
                    await self.queue.enqueue(stale_id)
                if stats["expired_recovered"] or stats["dead_lettered"]:
                    logger.info("Reconciler stats: %s", stats)
                depth, oldest, _ = await self.queue.depth(), None, None
                async with SessionLocal() as db:
                    from app.jobs import queue_metrics

                    db_depth, oldest, _ = await queue_metrics(db)
                    QUEUE_DEPTH.set(db_depth)
                    OLDEST_JOB_AGE.set(oldest or 0)
                _ = depth
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Reconciliation cycle failed")
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=10.0)
            except asyncio.TimeoutError:
                pass

    async def report_status_loop(self) -> None:
        while not self.stop_event.is_set():
            worker_state["gpu"] = detect_gpu()
            gpu = worker_state["gpu"]
            GPU_AVAILABLE.set(1 if gpu["gpu_available"] else 0)
            if gpu["gpu_utilization_pct"] is not None:
                GPU_UTILIZATION.set(gpu["gpu_utilization_pct"])
            if gpu["gpu_memory_used_mb"] is not None:
                GPU_MEMORY_USED_MB.set(gpu["gpu_memory_used_mb"])
            try:
                async with SessionLocal() as db:
                    row = await db.get(WorkerHeartbeat, settings.worker_id)
                    if row is None:
                        row = WorkerHeartbeat(
                            worker_id=settings.worker_id,
                            worker_version=settings.worker_version,
                            mode=settings.worker_mode,
                        )
                        db.add(row)
                    row.worker_version = settings.worker_version
                    row.mode = settings.worker_mode
                    row.gpu_available = gpu["gpu_available"]
                    row.gpu_name = gpu["gpu_name"]
                    row.gpu_utilization_pct = gpu["gpu_utilization_pct"]
                    row.gpu_memory_used_mb = gpu["gpu_memory_used_mb"]
                    row.gpu_memory_total_mb = gpu["gpu_memory_total_mb"]
                    row.active_job_id = worker_state["active_job_id"]
                    row.current_stage = worker_state["current_stage"]
                    row.draining = worker_state["draining"]
                    row.model_load_ms = worker_state["model_load_ms"]
                    row.updated_at = datetime.now(timezone.utc)
                    await db.commit()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Failed to report worker status")
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass

    async def process_one(self, raw_job_id: str) -> None:
        job_id = uuid.UUID(raw_job_id)
        async with SessionLocal() as db:
            leased = await try_lease_job(db, job_id, settings.worker_id, settings.lease_seconds)
            if leased is None:
                await self.queue.ack(settings.worker_id, job_id)
                logger.info("Ignored duplicate or ineligible delivery for job %s", job_id)
                return
            job, attempt = leased
            job_id_var.set(str(job.id))
            media_id_var.set(str(job.media_id))
            attempt_id_var.set(str(attempt.id))
            worker_state["active_job_id"] = job.id
            ACTIVE_JOBS.inc()

        hb_task = asyncio.create_task(self.heartbeat_loop(job.id, attempt.id))
        outcome = "succeeded"
        try:
            async with SessionLocal() as db:
                db_job = await db.get(ProcessingJob, job.id)
                db_attempt = await db.get(type(attempt), attempt.id)
                await self.pipeline.run(db, db_job, db_attempt, should_stop=lambda: worker_state["draining"])
            await self.queue.ack(settings.worker_id, job.id)
            logger.info("Completed and acknowledged job %s", job.id)
        except ShutdownRequested:
            outcome = "released"
            async with SessionLocal() as db:
                db_job = await db.get(ProcessingJob, job.id)
                db_attempt = await db.get(type(attempt), attempt.id)
                await release_job_lease(db, db_job, db_attempt)
            await self.queue.requeue(settings.worker_id, job.id)
            logger.info("Released job %s at stage boundary for graceful replacement", job.id)
        except Exception as exc:
            logger.exception("Job %s failed during processing", job.id)
            async with SessionLocal() as db:
                db_job = await db.get(ProcessingJob, job.id)
                db_attempt = await db.get(type(attempt), attempt.id)
                result = await fail_attempt(db, db_job, db_attempt, exc)
                outcome = result
                if result == "retry":
                    await asyncio.sleep(0.1)
                    await self.queue.requeue(settings.worker_id, job.id)
                else:
                    await self.queue.ack(settings.worker_id, job.id)
        finally:
            hb_task.cancel()
            await asyncio.gather(hb_task, return_exceptions=True)
            worker_state["active_job_id"] = None
            worker_state["current_stage"] = None
            ACTIVE_JOBS.dec()
            JOB_OUTCOMES.labels(outcome, settings.worker_mode).inc()
            job_id_var.set(None)
            media_id_var.set(None)
            attempt_id_var.set(None)

    async def run(self) -> None:
        load_ms = await self.pipeline.warmup()
        worker_state["model_load_ms"] = load_ms
        MODEL_LOAD_TIME.set(load_ms / 1000.0)
        worker_state["ready"] = True
        logger.info("Worker %s ready (mode=%s) in %.1f ms", settings.worker_id, settings.worker_mode, load_ms)

        tasks = [
            asyncio.create_task(self.reconcile_loop()),
            asyncio.create_task(self.report_status_loop()),
        ]
        try:
            while not worker_state["draining"]:
                raw = await self.queue.claim(settings.worker_id, timeout=2)
                if raw is not None:
                    await self.process_one(raw)
        finally:
            self.stop_event.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.queue.close()
            logger.info("Worker %s stopped cleanly", settings.worker_id)


def create_worker_app(runner: WorkerRunner) -> FastAPI:
    app = FastAPI(title="ClipSense Worker", docs_url=None, redoc_url=None)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "draining": worker_state["draining"]}

    @app.get("/readyz")
    async def readyz():
        if not worker_state["ready"] or worker_state["draining"]:
            return JSONResponse(status_code=503, content={"ready": False, "draining": worker_state["draining"]})
        return {"ready": True, "model_load_ms": worker_state["model_load_ms"]}

    @app.get("/metrics")
    async def metrics():
        from fastapi import Response
        from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


async def main() -> None:
    configure_logging()
    runner = WorkerRunner()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, runner.request_shutdown)

    import uvicorn

    app = create_worker_app(runner)
    config = uvicorn.Config(app, host="0.0.0.0", port=settings.worker_http_port, log_level="warning")
    server = uvicorn.Server(config)
    server_task = asyncio.create_task(server.serve())
    try:
        await runner.run()
    finally:
        server.should_exit = True
        await server_task


if __name__ == "__main__":
    asyncio.run(main())
