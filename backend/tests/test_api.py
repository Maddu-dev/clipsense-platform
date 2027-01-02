import io
import uuid

import pytest
from httpx import AsyncClient

from app.config import get_settings
from app.db import SessionLocal
from app.models import MediaAsset
from app.queue import JobQueue
from worker.runner import WorkerRunner


@pytest.mark.asyncio
async def test_production_startup_rejects_default_admin_token(monkeypatch):
    from app.main import app, lifespan

    settings = get_settings()
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "admin_api_token", "dev-admin-token")
    with pytest.raises(RuntimeError, match="Refusing to start"):
        async with lifespan(app):
            pass  # pragma: no cover - must never be reached
    monkeypatch.setattr(settings, "environment", "local")


@pytest.mark.asyncio
async def test_health_and_readiness(client: AsyncClient):
    health = await client.get("/healthz")
    assert health.status_code == 200
    assert health.headers["x-correlation-id"]
    ready = await client.get("/readyz")
    assert ready.status_code == 200


@pytest.mark.asyncio
async def test_media_library_search_and_detail(client: AsyncClient, seeded_sample: uuid.UUID):
    res = await client.get("/api/v1/media", params={"q": "ClipSense"})
    assert res.status_code == 200
    assert len(res.json()) == 1
    res = await client.get("/api/v1/media", params={"q": "nonexistent-title"})
    assert res.json() == []
    res = await client.get("/api/v1/media", params={"topic": "pgvector"})
    assert len(res.json()) == 1

    detail = await client.get(f"/api/v1/media/{seeded_sample}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "ready"
    assert len(body["segments"]) == 4
    assert body["pipeline_version"] == "1.0.0"

    missing = await client.get(f"/api/v1/media/{uuid.uuid4()}")
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_keyword_and_semantic_transcript_search(client: AsyncClient, seeded_sample: uuid.UUID):
    kw = await client.get(
        f"/api/v1/media/{seeded_sample}/search", params={"q": "pgvector", "mode": "keyword"}
    )
    assert kw.status_code == 200
    assert len(kw.json()["results"]) == 1
    assert kw.json()["results"][0]["start_seconds"] == 12.0

    sem = await client.get(
        f"/api/v1/media/{seeded_sample}/search",
        params={"q": "semantic search", "mode": "semantic"},
    )
    assert sem.status_code == 200
    assert sem.json()["results"][0]["segment_index"] == 2


@pytest.mark.asyncio
async def test_upload_requires_admin_auth(client: AsyncClient):
    payload = {
        "filename": "clip.mp4",
        "content_type": "video/mp4",
        "size_bytes": 1024,
        "title": "Test",
        "description": "",
        "idempotency_key": "auth-check-1",
    }
    assert (await client.post("/api/v1/uploads/presign", json=payload)).status_code == 401
    assert (
        await client.post(
            "/api/v1/uploads/presign",
            json=payload,
            headers={"Authorization": "Bearer wrong-token"},
        )
    ).status_code == 403


@pytest.mark.asyncio
async def test_upload_rejected_when_gpu_offline(client: AsyncClient, admin_headers: dict, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "live_gpu_enabled", False)
    payload = {
        "filename": "clip.mp4",
        "content_type": "video/mp4",
        "size_bytes": 1024,
        "title": "Offline test",
        "description": "",
        "idempotency_key": "offline-check-1",
    }
    res = await client.post("/api/v1/uploads/presign", json=payload, headers=admin_headers)
    assert res.status_code == 503
    assert "Live GPU processing is currently offline." in res.json()["detail"]
    dash = await client.get("/api/v1/dashboard/status")
    assert dash.json()["offline_message"] == "Live GPU processing is currently offline."


@pytest.mark.asyncio
async def test_upload_validation_limits(
    client: AsyncClient, admin_headers: dict, redis_queue: JobQueue
):
    settings = get_settings()
    oversized = {
        "filename": "big.mp4",
        "content_type": "video/mp4",
        "size_bytes": settings.max_upload_bytes + 1,
        "title": "Too big",
        "description": "",
        "idempotency_key": "too-big-1",
    }
    assert (
        await client.post("/api/v1/uploads/presign", json=oversized, headers=admin_headers)
    ).status_code == 413

    bad_type = {
        "filename": "evil.exe",
        "content_type": "application/x-msdownload",
        "size_bytes": 1024,
        "title": "Bad type",
        "description": "",
        "idempotency_key": "bad-type-1",
    }
    assert (
        await client.post("/api/v1/uploads/presign", json=bad_type, headers=admin_headers)
    ).status_code == 415

    ok = await client.post(
        "/api/v1/uploads/presign",
        json={
            "filename": "fake.mp4",
            "content_type": "video/mp4",
            "size_bytes": 100,
            "title": "Fake bytes",
            "description": "",
            "idempotency_key": "fake-bytes-1",
        },
        headers=admin_headers,
    )
    presign = ok.json()
    unauth = await client.put(
        presign["upload_url"],
        content=b"this is definitely not a real mp4 container",
        headers={"Content-Type": "video/mp4"},
    )
    assert unauth.status_code == 401
    await client.put(
        presign["upload_url"],
        content=b"this is definitely not a real mp4 container",
        headers={**admin_headers, "Content-Type": "video/mp4"},
    )
    # Confirm only checks that the object exists in storage; content validation
    # happens on the worker after download.
    confirm = await client.post(
        "/api/v1/uploads/confirm",
        json={"media_id": presign["media_id"], "idempotency_key": "fake-bytes-1"},
        headers=admin_headers,
    )
    assert confirm.status_code == 200
    job_id = confirm.json()["id"]

    # The worker rejects permanently invalid media without consuming retries.
    runner = WorkerRunner(worker_id="worker-validation")
    raw = await redis_queue.claim("worker-validation", timeout=1)
    assert raw is not None
    await runner.process_one(raw)

    detail = await client.get(f"/api/v1/media/{presign['media_id']}")
    assert detail.json()["status"] == "failed"
    job_detail = await client.get(f"/api/v1/jobs/{job_id}")
    assert job_detail.json()["status"] == "dead_letter"
    assert "valid media container" in (job_detail.json()["error_message"] or "")
    assert await redis_queue.depth() == 0


@pytest.mark.asyncio
async def test_dashboard_includes_active_worker_heartbeat(client: AsyncClient, clean_db):
    from app.models import WorkerHeartbeat

    clean_db.add(
        WorkerHeartbeat(
            worker_id="worker-test-1",
            worker_version="0.1.0",
            mode="mock",
            gpu_available=False,
            gpu_name="mock-cpu",
            gpu_utilization_pct=0.0,
            draining=False,
        )
    )
    await clean_db.commit()
    res = await client.get("/api/v1/dashboard/status")
    assert res.status_code == 200
    body = res.json()
    assert len(body["workers"]) == 1
    assert body["workers"][0]["worker_id"] == "worker-test-1"
    assert body["workers"][0]["gpu_name"] == "mock-cpu"


@pytest.mark.asyncio
async def test_full_upload_to_ready_pipeline(
    client: AsyncClient, admin_headers: dict, sample_video_file, redis_queue: JobQueue
):
    idem = f"e2e-{uuid.uuid4()}"
    presign = (
        await client.post(
            "/api/v1/uploads/presign",
            json={
                "filename": "sample.mp4",
                "content_type": "video/mp4",
                "size_bytes": sample_video_file.stat().st_size,
                "title": "Integration clip",
                "description": "Uploaded in integration test",
                "idempotency_key": idem,
            },
            headers=admin_headers,
        )
    ).json()
    put = await client.put(
        presign["upload_url"],
        content=sample_video_file.read_bytes(),
        headers={**admin_headers, "Content-Type": "video/mp4"},
    )
    assert put.status_code == 200
    # A key without a matching pending upload is rejected
    stray = await client.put(
        "/api/v1/uploads/local/uploads/00000000-0000-0000-0000-000000000099/orphan.mp4",
        content=b"data",
        headers={**admin_headers, "Content-Type": "video/mp4"},
    )
    assert stray.status_code == 404

    job_res = await client.post(
        "/api/v1/uploads/confirm",
        json={"media_id": presign["media_id"], "idempotency_key": idem},
        headers=admin_headers,
    )
    assert job_res.status_code == 200
    job_id = job_res.json()["id"]
    assert await redis_queue.depth() == 1

    # Duplicate confirm with same idempotency key returns the same job and does not re-enqueue
    dup = await client.post(
        "/api/v1/uploads/confirm",
        json={"media_id": presign["media_id"], "idempotency_key": idem},
        headers=admin_headers,
    )
    assert dup.json()["id"] == job_id
    assert await redis_queue.depth() == 1

    # Duplicate Redis delivery is ignored after lease acquisition
    await redis_queue.enqueue(job_id)
    runner = WorkerRunner(worker_id="worker-e2e")
    for _ in range(2):
        raw = await redis_queue.claim("worker-e2e", timeout=1)
        assert raw is not None
        await runner.process_one(raw)

    detail = await client.get(f"/api/v1/media/{presign['media_id']}")
    body = detail.json()
    assert body["status"] == "ready"
    assert body["summary"]
    assert len(body["segments"]) == 3
    assert len(body["chapters"]) == 2
    assert body["worker_version"] == "0.1.0"

    job_detail = await client.get(f"/api/v1/jobs/{job_id}")
    jd = job_detail.json()
    assert jd["status"] == "ready"
    assert len(jd["attempts"]) == 1
    assert jd["attempts"][0]["status"] == "succeeded"
    assert "transcribe" in jd["attempts"][0]["stage_durations_ms"]
    _ = io, SessionLocal, MediaAsset


@pytest.mark.asyncio
async def test_media_delete_removes_storage_artifacts(
    client: AsyncClient, admin_headers: dict, sample_video_file
):
    idem = f"del-{uuid.uuid4()}"
    presign = (
        await client.post(
            "/api/v1/uploads/presign",
            json={
                "filename": "sample.mp4",
                "content_type": "video/mp4",
                "size_bytes": sample_video_file.stat().st_size,
                "title": "To delete",
                "description": "",
                "idempotency_key": idem,
            },
            headers=admin_headers,
        )
    ).json()
    put = await client.put(
        presign["upload_url"],
        content=sample_video_file.read_bytes(),
        headers={**admin_headers, "Content-Type": "video/mp4"},
    )
    assert put.status_code == 200

    from app.routers.media import storage as media_storage

    key = f"uploads/{presign['media_id']}/original.mp4"
    assert media_storage.local_path(key).exists()

    unauth = await client.delete(f"/api/v1/media/{presign['media_id']}")
    assert unauth.status_code == 401
    res = await client.delete(f"/api/v1/media/{presign['media_id']}", headers=admin_headers)
    assert res.status_code == 204
    assert not media_storage.local_path(key).exists()
    gone = await client.get(f"/api/v1/media/{presign['media_id']}")
    assert gone.status_code == 404


@pytest.mark.asyncio
async def test_upload_workflow_retryable_after_lost_responses(
    client: AsyncClient, admin_headers: dict, sample_video_file, redis_queue: JobQueue
):
    """Presign response lost -> same key returns same media; confirm response lost
    -> same key returns same job without duplicating queue entries."""
    idem = f"retry-{uuid.uuid4()}"
    payload = {
        "filename": "retry.mp4",
        "content_type": "video/mp4",
        "size_bytes": sample_video_file.stat().st_size,
        "title": "Retryable upload",
        "description": "",
        "idempotency_key": idem,
    }
    first = (
        await client.post("/api/v1/uploads/presign", json=payload, headers=admin_headers)
    ).json()
    # Lost response: client re-submits the identical presign request.
    second = (
        await client.post("/api/v1/uploads/presign", json=payload, headers=admin_headers)
    ).json()
    assert second["media_id"] == first["media_id"]

    put = await client.put(
        second["upload_url"],
        content=sample_video_file.read_bytes(),
        headers={**admin_headers, "Content-Type": "video/mp4"},
    )
    assert put.status_code == 200

    confirm = await client.post(
        "/api/v1/uploads/confirm",
        json={"media_id": first["media_id"], "idempotency_key": idem},
        headers=admin_headers,
    )
    assert confirm.status_code == 200
    job_id = confirm.json()["id"]

    # Lost confirm response: retrying returns the same job, no duplicate enqueue.
    retry = await client.post(
        "/api/v1/uploads/confirm",
        json={"media_id": first["media_id"], "idempotency_key": idem},
        headers=admin_headers,
    )
    assert retry.status_code == 200
    assert retry.json()["id"] == job_id
    assert await redis_queue.depth() == 1

    # A presign for an already-confirmed key is still rejected.
    late = await client.post("/api/v1/uploads/presign", json=payload, headers=admin_headers)
    assert late.status_code == 409


@pytest.mark.asyncio
async def test_same_idempotency_key_cannot_cross_media(
    client: AsyncClient, admin_headers: dict, sample_video_file
):
    """A key bound to media A must not confirm media B (and vice versa)."""
    idem_a = f"cross-{uuid.uuid4()}"
    presign_a = (
        await client.post(
            "/api/v1/uploads/presign",
            json={
                "filename": "a.mp4",
                "content_type": "video/mp4",
                "size_bytes": sample_video_file.stat().st_size,
                "title": "Media A",
                "description": "",
                "idempotency_key": idem_a,
            },
            headers=admin_headers,
        )
    ).json()
    await client.put(
        presign_a["upload_url"],
        content=sample_video_file.read_bytes(),
        headers={**admin_headers, "Content-Type": "video/mp4"},
    )
    ok = await client.post(
        "/api/v1/uploads/confirm",
        json={"media_id": presign_a["media_id"], "idempotency_key": idem_a},
        headers=admin_headers,
    )
    assert ok.status_code == 200

    idem_b = f"cross-{uuid.uuid4()}"
    presign_b = (
        await client.post(
            "/api/v1/uploads/presign",
            json={
                "filename": "b.mp4",
                "content_type": "video/mp4",
                "size_bytes": sample_video_file.stat().st_size,
                "title": "Media B",
                "description": "",
                "idempotency_key": idem_b,
            },
            headers=admin_headers,
        )
    ).json()
    await client.put(
        presign_b["upload_url"],
        content=sample_video_file.read_bytes(),
        headers={**admin_headers, "Content-Type": "video/mp4"},
    )

    # B's file confirmed under A's key -> 409; A's media under B's key -> 409.
    cross_ab = await client.post(
        "/api/v1/uploads/confirm",
        json={"media_id": presign_b["media_id"], "idempotency_key": idem_a},
        headers=admin_headers,
    )
    assert cross_ab.status_code == 409
    cross_ba = await client.post(
        "/api/v1/uploads/confirm",
        json={"media_id": presign_a["media_id"], "idempotency_key": idem_b},
        headers=admin_headers,
    )
    assert cross_ba.status_code == 409

    # Each media confirms cleanly under its own key.
    confirm_b = await client.post(
        "/api/v1/uploads/confirm",
        json={"media_id": presign_b["media_id"], "idempotency_key": idem_b},
        headers=admin_headers,
    )
    assert confirm_b.status_code == 200


@pytest.mark.asyncio
async def test_confirm_rejects_oversized_stored_object(
    client: AsyncClient, admin_headers: dict, sample_video_file, monkeypatch
):
    """Direct-to-S3 uploads bypass the streaming size cap, so confirm enforces the
    configured maximum against the stored object's size and fails the upload."""
    from app.routers import uploads as uploads_router

    idem = f"big-{uuid.uuid4()}"
    presign = (
        await client.post(
            "/api/v1/uploads/presign",
            json={
                "filename": "big.mp4",
                "content_type": "video/mp4",
                "size_bytes": sample_video_file.stat().st_size,
                "title": "Oversized",
                "description": "",
                "idempotency_key": idem,
            },
            headers=admin_headers,
        )
    ).json()
    await client.put(
        presign["upload_url"],
        content=sample_video_file.read_bytes(),
        headers={**admin_headers, "Content-Type": "video/mp4"},
    )

    settings = get_settings()

    class _OversizedStorage:
        def head_object(self, key):
            return {"ContentLength": settings.max_upload_bytes + 1, "ContentType": "video/mp4"}

        def delete_prefix(self, prefix):
            return 1

    monkeypatch.setattr(uploads_router, "storage", _OversizedStorage())

    confirm = await client.post(
        "/api/v1/uploads/confirm",
        json={"media_id": presign["media_id"], "idempotency_key": idem},
        headers=admin_headers,
    )
    assert confirm.status_code == 413
    detail = await client.get(f"/api/v1/media/{presign['media_id']}")
    assert detail.json()["status"] == "failed"
