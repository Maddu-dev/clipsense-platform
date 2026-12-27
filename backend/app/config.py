import os
import socket
import uuid
from functools import lru_cache
from urllib.parse import quote_plus

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_worker_id() -> str:
    """Unique identity per pod: explicit WORKER_ID env (e.g. pod name from the
    downward API) wins; otherwise derive from hostname plus a random suffix so
    two replicas on the same node never share an identity."""
    return os.environ.get("WORKER_ID") or f"worker-{socket.gethostname()}-{uuid.uuid4().hex[:8]}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_version: str = "0.1.0"
    environment: str = "local"

    database_url: str = "postgresql+asyncpg://clipsense:clipsense@localhost:5432/clipsense"
    database_host: str | None = None
    database_port: int = 5432
    database_name: str = "clipsense"
    database_user: str = "clipsense"
    database_password: str | None = None

    redis_url: str = "redis://localhost:6379/0"
    redis_host: str | None = None
    redis_port: int = 6379
    redis_password: str | None = None

    storage_backend: str = "local"
    local_storage_dir: str = "./artifacts/storage"
    s3_endpoint_url: str | None = "http://localhost:9000"
    s3_region: str = "us-east-1"
    s3_bucket: str = "clipsense-media"
    s3_access_key_id: str | None = "minioadmin"
    s3_secret_access_key: str | None = "minioadmin"
    s3_public_base_url: str | None = "http://localhost:9000/clipsense-media"

    admin_api_token: str = "dev-admin-token"

    live_gpu_enabled: bool = False

    worker_mode: str = "mock"
    worker_id: str = Field(default_factory=_default_worker_id)
    worker_http_port: int = 8001
    worker_version: str = "0.1.0"
    pipeline_version: str = "1.0.0"
    lease_seconds: int = 60
    heartbeat_seconds: int = 15
    max_attempts: int = 3

    whisper_model: str = "small"
    whisper_device: str = "cuda"
    whisper_compute_type: str = "float16"
    summary_model_url: str = "http://localhost:8080/v1/chat/completions"
    summary_model_name: str = "Qwen/Qwen2.5-3B-Instruct"
    summary_model_api_key: str | None = None
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_provider: str = "fastembed"
    embedding_dimensions: int = 384

    max_upload_bytes: int = 104_857_600
    max_duration_seconds: int = 300

    cors_origins: str = "http://localhost:5173,http://localhost:8080,http://localhost:4173"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def resolved_database_url(self) -> str:
        if self.database_host:
            pwd = quote_plus(self.database_password or "")
            auth = f"{quote_plus(self.database_user)}:{pwd}@" if pwd else f"{quote_plus(self.database_user)}@"
            return f"postgresql+asyncpg://{auth}{self.database_host}:{self.database_port}/{self.database_name}"
        return self.database_url

    @property
    def resolved_redis_url(self) -> str:
        if self.redis_host:
            auth = f":{quote_plus(self.redis_password)}@" if self.redis_password else ""
            return f"redis://{auth}{self.redis_host}:{self.redis_port}/0"
        return self.redis_url


@lru_cache
def get_settings() -> Settings:
    return Settings()
