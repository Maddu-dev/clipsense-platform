# ClipSense AI

Asynchronous GPU video intelligence: turn raw video into a searchable, chaptered, summarized
workspace. FastAPI + PostgreSQL/pgvector + Redis backend, React + TypeScript frontend,
and a pluggable worker pipeline (Faster-Whisper transcription → schema-validated instruct
summarization → transcript embeddings).

The public demo (library, playback, search) is fully usable with **no GPU attached** — only
administrative uploads require live processing to be enabled.

## Repository layout

```
backend/            FastAPI app, async worker, Alembic migrations, seed + sample generator, tests
  app/              API: routers, job state machine, storage (S3/local), queue, search, metrics
  worker/           Pipeline stages (extract → transcribe → summarize → index), runner loop
  scripts/          generate_sample.py (CC0 narrated MP4 via FFmpeg+Flite), seed.py
  alembic/          Expand-and-contract migrations (pgvector + pg_trgm)
  tests/            Unit (mocked models), API integration, job recovery/idempotency tests
frontend/           React 18 + TypeScript + Vite; pages, components, Playwright E2E tests
context             Original product/commission specification
backup/             Reference DevOps tooling (Docker/Compose/Helm/Terraform/CI) — not part of the app
```

## Prerequisites (native local run)

- Python 3.11+, Node 20+, FFmpeg, PostgreSQL 16 with `pgvector` + `pg_trgm`, Redis 7
- The worker needs no GPU in `mock` mode; `real` mode additionally wants `faster-whisper` extras
  (`pip install ".[gpu]"` — CTranslate2, no PyTorch) plus an OpenAI-compatible instruct endpoint

```bash
# 1. Database + Redis
sudo service postgresql start && sudo service redis-server start
sudo -u postgres psql -c "CREATE USER clipsense WITH PASSWORD 'clipsense'"
sudo -u postgres psql -c "CREATE DATABASE clipsense OWNER clipsense"
sudo -u postgres psql -d clipsense -c "CREATE EXTENSION vector; CREATE EXTENSION pg_trgm"

# 2. Backend
cd backend && python3 -m venv .venv && .venv/bin/pip install -e ".[embeddings,dev]"
cp ../.env.example ../.env          # defaults work for local dev
.venv/bin/alembic upgrade head
.venv/bin/python -m scripts.seed    # generates + seeds the CC0 narrated sample

# 3. Run API + worker
.venv/bin/uvicorn app.main:app --port 8000 &
WORKER_HTTP_PORT=8011 .venv/bin/python -m worker.runner &

# 4. Frontend (dev server with proxy, or production build)
cd ../frontend && npm install
npm run dev                          # http://localhost:5173
# or: npm run build && npm run preview   # http://localhost:4173
```

Or use the shorthand: `make install && make seed && make dev`.

## Configuration

All settings live in `.env` (see `.env.example`). Key ones:

| Setting | Purpose |
| --- | --- |
| `LIVE_GPU_ENABLED` | `false` → uploads return 503 with "Live GPU processing is currently offline." |
| `WORKER_MODE` | `mock` (no GPU) or `real` (FFmpeg + Faster-Whisper + instruct model) |
| `STORAGE_BACKEND` | `local` (files on disk, zero deps) or `s3` (S3/MinIO presigned URLs) |
| `ADMIN_API_TOKEN` | Bearer token required for presign/confirm/retry/delete |
| `EMBEDDING_PROVIDER` | `fastembed` (BGE-small ONNX on CPU) or `hashing` (tests/offline) |
| `WHISPER_*`, `SUMMARY_MODEL_URL/NAME` | Real worker model configuration |

## What the app does

**Video workspace** — responsive player, AI summary, timestamped chapters, and a transcript
with keyword (`ILIKE`/trigram) and semantic (pgvector cosine) search. Clicking any chapter,
segment, or search result seeks the player to that moment.

**Asynchronous processing** — authorized upload → presigned URL → direct-to-storage PUT →
confirm creates a durable PostgreSQL job and publishes its ID to Redis → worker leases it.
Stages checkpoint (`extract`, `transcribe`, `summarize`, `index`); results are committed
transactionally and only then acknowledged.

**Reliability** — explicit job-state machine, idempotency keys, atomic lease acquisition,
heartbeats with expiry, bounded exponential backoff, terminal dead-letter after
`max_attempts`, abandoned-job reconciliation, and idempotent stage retries
(unique `(media_id, segment_index)` / `(media_id, chapter_index)` / `(job_id, stage)`
constraints mean a retried stage never duplicates results). `attempt_count` is monotonic
for audit history; `failure_count` drives backoff/dead-letter decisions, so a graceful
worker release never consumes retry budget.

**Graceful single-worker replacement** — on SIGTERM the worker stops claiming new jobs,
finishes the current stage boundary, checkpoints, releases the lease without a failure,
requeues to Redis, and exits; the replacement resumes eligible jobs automatically.

**Processing dashboard** (`/dashboard`) — queue depth, oldest queued age, active stage,
recent outcomes/durations, app/worker/pipeline versions, GPU availability + utilization +
memory (NVML when present), and clear upgrade/offline banners.

## Testing

```bash
cd backend && .venv/bin/pytest -v          # 24 tests: unit (mocked), API, recovery/idempotency
cd ../frontend && npx playwright test      # 4 browser tests on seeded data
```

Run the real Whisper path locally (CPU, small model): install `.[gpu]`, set
`WORKER_MODE=real`, `WHISPER_DEVICE=cpu`, `WHISPER_COMPUTE_TYPE=int8`.

## API surface (v1)

- `GET /api/v1/media` · `GET /api/v1/media/{id}` · `DELETE /api/v1/media/{id}` (admin)
- `GET /api/v1/media/{id}/search?q=…&mode=keyword|semantic`
- `POST /api/v1/uploads/presign` · `PUT {upload_url}` · `POST /api/v1/uploads/confirm` (admin)
- `GET /api/v1/jobs` · `GET /api/v1/jobs/{id}` · `POST /api/v1/jobs/{id}/retry` (admin)
- `GET /api/v1/dashboard/status` · `GET /api/v1/version`
- `GET /healthz` · `GET /readyz` · `GET /metrics` (Prometheus)
- Interactive docs at `/api/docs`

## Limitations

- One worker holds the single-GPU lease; concurrent GPU jobs queue (by design).
- Instruct summarization requires a reachable OpenAI-compatible endpoint in `real` mode;
  schema-invalid model output is rejected and retried.
- Semantic search quality depends on the configured embedding provider.
- Deployment/containerization is intentionally out of scope for this repo (see `backup/`).


