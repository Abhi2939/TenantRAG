"""A tiny job queue on a Redis list. Messages are only pointers: the job's data
and status live in Postgres."""
import json

import redis

from app.config import settings

QUEUE_KEY = "ingest_queue"

_client: redis.Redis | None = None


def _redis() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_timeout=30,         # must be longer than the longest blocking wait
            socket_connect_timeout=5,
        )
    return _client


def enqueue_job(tenant_id: int, job_id: int) -> None:
    """Producer: push a pointer to the job onto the left end of the list."""
    _redis().lpush(QUEUE_KEY, json.dumps({"tenant_id": tenant_id, "job_id": job_id}))


def dequeue_job(timeout: int = 5) -> tuple[int, int] | None:
    """Consumer: wait up to `timeout` seconds for a message from the right end of the
    list. Returns (tenant_id, job_id), or None if nothing arrived."""
    item = _redis().brpop(QUEUE_KEY, timeout=timeout)
    if item is None:
        return None
    _key, payload = item
    msg = json.loads(payload)
    return msg["tenant_id"], msg["job_id"]