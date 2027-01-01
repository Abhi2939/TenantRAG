"FastAPI app and routes only"

from contextlib import asynccontextmanager

import groq
from fastapi import FastAPI, File, HTTPException, UploadFile,Depends

from app.db import close_pool, init_db, get_job
from app.generate import generate
from app.ingest import ingest_document, load_text
from app.retrieve import retrieve
from app.schemas import IngestResponse,QueryRequest,QueryResponse,JobResponse
from app.auth import require_tenant
from app.config import settings

@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.admin_database_url: 
        init_db()
    yield
    close_pool()


app = FastAPI(title="TenantRAG",lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    return {"status":"ok"}

@app.post("/ingest",response_model=IngestResponse)
def ingest(file:UploadFile= File(...),
           tenant_id: int = Depends(require_tenant),
           ) -> IngestResponse:

    name = file.filename or "uplaod.txt"
    data = file.file.read()

    try:
        text = load_text(name,data)
        doc_id, n_chunks = ingest_document(name,text,tenant_id=tenant_id)

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    return IngestResponse(document_id=doc_id,source=name,chunks=n_chunks)

@app.post("/query",response_model=QueryResponse)
def query(req:QueryRequest,
          tenant_id: int = Depends(require_tenant),
          ) -> QueryResponse:
    
    chunks = retrieve(req.question,tenant_id=tenant_id,k=req.top_k)

    try:
        answer = generate(req.question, chunks)

    except RuntimeError as e:
        raise HTTPException(status_code=503,detail=str(e))

    except groq.APIError as e:
        raise HTTPException(status_code=502,detail=f"LLM provider error: {e}")
    return QueryResponse(answer=answer,sources=chunks)

@app.get("/jobs/{job_id}", response_model=JobResponse)
def job_status(
    job_id: int,
    tenant_id: int = Depends(require_tenant),
) -> JobResponse:
    job = get_job(tenant_id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return job

