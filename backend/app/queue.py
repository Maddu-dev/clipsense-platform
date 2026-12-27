import uuid

from redis.asyncio import Redis

READY_QUEUE = "clipsense:jobs:ready"
PROCESSING_PREFIX = "clipsense:jobs:processing:"


class JobQueue:
    """Redis reliable delivery queue. PostgreSQL remains the system of record."""

    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    @classmethod
    def from_url(cls, url: str) -> "JobQueue":
        return cls(Redis.from_url(url, decode_responses=True))

    def processing_list(self, worker_id: str) -> str:
        return f"{PROCESSING_PREFIX}{worker_id}"

    async def enqueue(self, job_id: uuid.UUID | str) -> None:
        await self.redis.lpush(READY_QUEUE, str(job_id))

    async def claim(self, worker_id: str, timeout: int = 5) -> str | None:
        result = await self.redis.brpoplpush(
            READY_QUEUE, self.processing_list(worker_id), timeout=timeout
        )
        return result

    async def ack(self, worker_id: str, job_id: uuid.UUID | str) -> None:
        await self.redis.lrem(self.processing_list(worker_id), 1, str(job_id))

    async def requeue(self, worker_id: str, job_id: uuid.UUID | str) -> None:
        pipe = self.redis.pipeline()
        pipe.lrem(self.processing_list(worker_id), 1, str(job_id))
        pipe.lpush(READY_QUEUE, str(job_id))
        await pipe.execute()

    async def depth(self) -> int:
        return int(await self.redis.llen(READY_QUEUE))

    async def remove_from_processing_lists(self, job_id: uuid.UUID | str) -> None:
        async for key in self.redis.scan_iter(match=f"{PROCESSING_PREFIX}*", count=100):
            await self.redis.lrem(key, 0, str(job_id))

    async def close(self) -> None:
        await self.redis.aclose()
