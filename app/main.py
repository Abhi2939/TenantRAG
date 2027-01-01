"FastAPI app and routes only"

from contextlib import asynccontextmanager

import groq
import redis
from fastapi import Depends, FastAPI, File, HTTPException, UploadFile

from app.auth import require_tenant
from app.config import settings
from app.db import close_pool, create_job, get_job, init_db
from app.generate import generate
from app.ingest import SUPPORTED
from app.jobqueue import enqueue_job
from app.retrieve import retrieve
from app.schemas import JobAccepted, JobResponse, QueryRequest, QueryResponse

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB: files are stored in Postgres for now


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.admin_database_url:
        init_db()
    yield
    close_pool()


app = FastAPI(title="TenantRAG", lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/ingest", response_model=JobAccepted, status_code=202)
def ingest(
    file: UploadFile = File(...),
    tenant_id: int = Depends(require_tenant),
) -> JobAccepted:
    name = file.filename or "upload.txt"
    if not name.lower().endswith(SUPPORTED):
        raise HTTPException(status_code=400, detail=f"Unsupported file type. Use one of {SUPPORTED}")

    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="Empty file")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large (10 MB limit)")

    job_id = create_job(tenant_id, name, data)
    try:
        enqueue_job(tenant_id, job_id)
    except redis.RedisError:
        # The job is saved in Postgres as 'queued'; a later sweep can re-queue it.
        raise HTTPException(status_code=503, detail=f"Queue unavailable; job {job_id} was saved")
    return JobAccepted(job_id=job_id, status="queued")


@app.get("/jobs/{job_id}", response_model=JobResponse)
def job_status(
    job_id: int,
    tenant_id: int = Depends(require_tenant),
) -> JobResponse:
    job = get_job(tenant_id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return job


@app.post("/query", response_model=QueryResponse)
def query(
    req: QueryRequest,
    tenant_id: int = Depends(require_tenant),
) -> QueryResponse:
    chunks = retrieve(req.question, tenant_id=tenant_id, k=req.top_k)

    try:
        answer = generate(req.question, chunks)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except groq.APIError as e:
        raise HTTPException(status_code=502, detail=f"LLM provider error: {e}")
    return QueryResponse(answer=answer, sources=chunks)