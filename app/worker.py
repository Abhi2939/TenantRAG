"""Process one ingestion job."""
import logging

from app.db import claim_job, fail_job, finish_job, tenant_connection
from app.ingest import load_text, prepare_chunks, store_document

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