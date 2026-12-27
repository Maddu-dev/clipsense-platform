import itertools
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

JobStatus = Literal[
    "queued",
    "leased",
    "transcribing",
    "summarizing",
    "indexing",
    "ready",
    "failed",
    "dead_letter",
]
MediaStatus = Literal[
    "queued", "transcribing", "summarizing", "indexing", "ready", "failed"
]
Stage = Literal["extract", "transcribe", "summarize", "index"]


class ChapterOutput(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    summary: str = ""
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(ge=0)


class SummaryOutput(BaseModel):
    """Strict schema validated against instruct-model JSON output."""

    summary: str = Field(min_length=10, max_length=4000)
    topics: list[str] = Field(min_length=1, max_length=10)
    chapters: list[ChapterOutput] = Field(min_length=1, max_length=30)

    @field_validator("chapters")
    @classmethod
    def chapters_ordered(cls, value: list[ChapterOutput]) -> list[ChapterOutput]:
        for ch in value:
            if ch.end_seconds < ch.start_seconds:
                raise ValueError("chapter end_seconds must be >= start_seconds")
        for prev, nxt in itertools.pairwise(value):
            if nxt.start_seconds < prev.start_seconds:
                raise ValueError("chapters must be ordered by start_seconds")
        return value


class SegmentSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    segment_index: int
    start_seconds: float
    end_seconds: float
    text: str


class ChapterSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    chapter_index: int
    title: str
    summary: str
    start_seconds: float
    end_seconds: float


class MediaListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    description: str
    topics: list[str]
    duration_seconds: float
    status: MediaStatus
    is_sample: bool
    media_uri: str
    thumbnail_uri: str | None
    license: str
    created_at: datetime
    playback_url: str | None = None
    thumbnail_playback_url: str | None = None


class MediaDetail(MediaListItem):
    source_uri: str | None
    summary: str | None
    app_version: str | None
    worker_version: str | None
    pipeline_version: str | None
    transcribe_model: str | None
    summary_model: str | None
    embedding_model: str | None
    updated_at: datetime
    segments: list[SegmentSchema] = []
    chapters: list[ChapterSchema] = []


class SearchResult(BaseModel):
    segment_id: uuid.UUID
    segment_index: int
    start_seconds: float
    end_seconds: float
    text: str
    score: float
    match_type: Literal["keyword", "semantic", "hybrid"]


class SearchResponse(BaseModel):
    media_id: uuid.UUID
    query: str
    mode: Literal["keyword", "semantic"]
    results: list[SearchResult]


class PresignRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(min_length=1, max_length=128)
    size_bytes: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    idempotency_key: str = Field(min_length=8, max_length=128)


class PresignResponse(BaseModel):
    media_id: uuid.UUID
    upload_url: str
    object_key: str
    headers: dict[str, str]
    expires_in: int = 900


class ConfirmUploadRequest(BaseModel):
    media_id: uuid.UUID
    idempotency_key: str = Field(min_length=8, max_length=128)


class JobSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    media_id: uuid.UUID
    idempotency_key: str
    status: JobStatus
    current_stage: str | None
    attempt_count: int
    failure_count: int
    max_attempts: int
    lease_owner: str | None
    lease_expires_at: datetime | None
    heartbeat_at: datetime | None
    next_retry_at: datetime | None
    error_message: str | None
    queued_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class AttemptSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    attempt_number: int
    worker_id: str
    worker_version: str
    status: str
    error_message: str | None
    stage_durations_ms: dict[str, float]
    started_at: datetime
    finished_at: datetime | None


class JobDetail(JobSchema):
    attempts: list[AttemptSchema] = []
    media_title: str | None = None


class WorkerStatus(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    worker_id: str
    worker_version: str
    mode: str
    gpu_available: bool
    gpu_name: str | None
    gpu_utilization_pct: float | None
    gpu_memory_used_mb: float | None
    gpu_memory_total_mb: float | None
    active_job_id: uuid.UUID | None
    current_stage: str | None
    draining: bool
    model_load_ms: float | None
    updated_at: datetime


class DashboardStatus(BaseModel):
    live_gpu_enabled: bool
    offline_message: str | None
    queue_depth: int
    oldest_queued_seconds: float | None
    active_jobs: list[JobSchema]
    recent_jobs: list[JobSchema]
    app_version: str
    pipeline_version: str
    workers: list[WorkerStatus]
    totals: dict[str, int]
