"""End-to-end S3 flow test against a real S3-compatible HTTP server.

Covered flow (corrections P2): presign -> direct PUT to the presigned URL ->
confirm verifies existence with HeadObject (no local file on the API pod) ->
durable PostgreSQL job + Redis publish -> worker downloads the object by its
canonical s3:// URI -> ffprobe validation -> ready -> playback URL returns 200.

MinIO's open-source binaries are no longer distributed (dl.min.io returns 410),
so the test server is moto's S3-compatible `moto_server` — the application only
sees an S3 endpoint via boto3, so the code path under test is identical.

Skipped automatically when moto_server is not installed (`pip install moto[server]`).
"""

import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import boto3
import httpx
import pytest
from botocore.exceptions import BotoCoreError, ClientError
from httpx import AsyncClient

S3_BUCKET = "clipsense-test"
S3_CREDS = ("testing", "testing")  # moto accepts any credentials
MOTO_SERVER = Path(sys.executable).parent / "moto_server"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="session")
def s3_endpoint():
    if not MOTO_SERVER.exists():
        pytest.skip("moto_server not available; install with: pip install 'moto[server]'")
    port = _free_port()
    proc = subprocess.Popen(
        [str(MOTO_SERVER), "-H", "127.0.0.1", "-p", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    endpoint = f"http://127.0.0.1:{port}"
    s3 = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=S3_CREDS[0],
        aws_secret_access_key=S3_CREDS[1],
        region_name="us-east-1",
    )
    try:
        for _ in range(100):
            if proc.poll() is not None:
                pytest.fail("moto_server exited during startup")
            try:
                s3.list_buckets()
                break
            except (BotoCoreError, ClientError):
                time.sleep(0.2)
        else:
            pytest.fail("moto_server did not become ready")
        s3.create_bucket(Bucket=S3_BUCKET)
        yield endpoint
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.mark.asyncio
async def test_s3_presign_upload_confirm_worker_playback(
    client: AsyncClient,
    admin_headers: dict,
    redis_queue,
    sample_video_file,
    s3_endpoint: str,
    monkeypatch,
):
    from app.config import Settings
    from app.routers import media as media_router
    from app.routers import uploads as uploads_router
    from app.storage import StorageService
    from worker.pipeline import Pipeline
    from worker.runner import WorkerRunner

    s3_settings = Settings(
        storage_backend="s3",
        s3_endpoint_url=s3_endpoint,
        s3_bucket=S3_BUCKET,
        s3_access_key_id=S3_CREDS[0],
        s3_secret_access_key=S3_CREDS[1],
        live_gpu_enabled=True,
        worker_mode="mock",
        embedding_provider="hashing",
    )
    s3_storage = StorageService(s3_settings)
    monkeypatch.setattr(uploads_router, "storage", s3_storage)
    monkeypatch.setattr(media_router, "storage", s3_storage)

    idem = f"s3-{uuid.uuid4()}"
    presign = (
        await client.post(
            "/api/v1/uploads/presign",
            json={
                "filename": "sample.mp4",
                "content_type": "video/mp4",
                "size_bytes": sample_video_file.stat().st_size,
                "title": "S3 flow clip",
                "description": "Uploaded through a real presigned URL",
                "idempotency_key": idem,
            },
            headers=admin_headers,
        )
    ).json()
    upload_url = presign["upload_url"]
    assert upload_url.startswith("http")

    # Browser-style direct upload to object storage, not through the API pod.
    async with httpx.AsyncClient(trust_env=False) as raw_http:
        put = await raw_http.put(
            upload_url,
            content=sample_video_file.read_bytes(),
            headers={"Content-Type": "video/mp4"},
        )
    assert put.status_code == 200

    # Media row stores the canonical s3:// URI, confirm only checks existence.
    detail = await client.get(f"/api/v1/media/{presign['media_id']}")
    body = detail.json()
    assert body["media_uri"].startswith(f"s3://{S3_BUCKET}/uploads/")

    confirm = await client.post(
        "/api/v1/uploads/confirm",
        json={"media_id": presign["media_id"], "idempotency_key": idem},
        headers=admin_headers,
    )
    assert confirm.status_code == 200

    # Worker downloads the object from S3, validates with ffprobe, processes it.
    runner = WorkerRunner(worker_id="worker-s3-test")
    runner.pipeline = Pipeline(s3_settings, s3_storage)
    raw_job = await redis_queue.claim("worker-s3-test", timeout=2)
    assert raw_job is not None
    await runner.process_one(raw_job)

    detail = await client.get(f"/api/v1/media/{presign['media_id']}")
    body = detail.json()
    assert body["status"] == "ready"
    assert body["duration_seconds"] > 0

    # playback_url is a real presigned GET against the S3 endpoint and serves the bytes.
    playback = body.get("playback_url")
    assert playback and playback.startswith("http")
    async with httpx.AsyncClient(trust_env=False) as raw_http:
        got = await raw_http.get(playback)
    assert got.status_code == 200
    assert len(got.content) == sample_video_file.stat().st_size
