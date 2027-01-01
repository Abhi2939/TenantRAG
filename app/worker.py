"""Process ingestion jobs from the queue."""
import logging
import signal
import time

import redis

from app.db import claim_job, close_pool, fail_job, finish_job, tenant_connection
from app.ingest import load_text, prepare_chunks, store_document
from app.jobqueue import dequeue_job

log = logging.getLogger("worker")


def process_job(tenant_id: int, job_id: int) -> None:
    job = claim_job(tenant_id, job_id)
    if job is None:
        log.info("job %s not claimable (already taken, finished, or not found)", job_id)
        return

    try:
        # Slow part first, with no transaction open.
        text = load_text(job["filename"], job["file_bytes"])
        chunks, vectors = prepare_chunks(text)

        # One transaction: document + chunks + job status, all or nothing.
        with tenant_connection(tenant_id) as conn:
            doc_id = store_document(conn, job["filename"], tenant_id, chunks, vectors)
            finish_job(conn, job_id, doc_id, len(chunks))
        log.info("job %s succeeded: %d chunks", job_id, len(chunks))
    except Exception as e:
        log.exception("job %s failed", job_id)
        fail_job(tenant_id, job_id, f"{type(e).__name__}: {e}")


_running = True


def _stop(signum, frame) -> None:
    global _running
    _running = False
    log.info("stop requested: finishing the current job, then exiting")


def run() -> None:
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    log.info("worker started, waiting for jobs")
    while _running:
        try:
            msg = dequeue_job(timeout=5)
        except redis.RedisError:
            log.exception("redis unavailable, retrying in 2 seconds")
            time.sleep(2)
            continue
        if msg is None:
            continue
        tenant_id, job_id = msg
        try:
            process_job(tenant_id, job_id)
        except Exception:
            # Never let one bad job kill the worker. A job stuck in 'running'
            # is picked up later by the lease check.
            log.exception("unexpected error on job %s", job_id)
    close_pool()
    log.info("worker stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run()