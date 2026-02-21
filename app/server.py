from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.models import JobSnapshot, StartJobRequest
from app.orchestrator import JobRegistry


app = FastAPI(
    title="DOJScanner",
    description="Crawl DOJ dumps for media files, PDF-related hints, and live metrics.",
    version="0.1.0",
)
registry = JobRegistry()

static_dir = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(static_dir / "index.html")


@app.post("/api/jobs/start", response_model=JobSnapshot)
async def start_job(request: StartJobRequest) -> JobSnapshot:
    state = registry.create_job(request)
    return state.snapshot()


@app.get("/api/jobs/{job_id}", response_model=JobSnapshot)
async def get_job(job_id: str) -> JobSnapshot:
    state = registry.get(job_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return state.snapshot()


@app.post("/api/jobs/{job_id}/stop", response_model=JobSnapshot)
async def stop_job(job_id: str) -> JobSnapshot:
    state = registry.cancel_job(job_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return state.snapshot()


@app.get("/api/jobs/{job_id}/results")
async def get_results(job_id: str) -> dict:
    state = registry.get(job_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Job not found")
    snapshot = state.snapshot()
    attempted_links = state.get_attempted_links()
    return {
        "job_id": state.job_id,
        "status": state.status,
        "count": len(state.findings),
        "findings": [item.to_dict() for item in state.findings],
        "attempted_links_count": len(attempted_links),
        "recent_links": snapshot.recent_links,
        "recent_errors": snapshot.recent_errors,
    }


@app.get("/api/jobs/{job_id}/attempted-links")
async def get_attempted_links(job_id: str) -> dict:
    state = registry.get(job_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Job not found")
    links = state.get_attempted_links()
    return {
        "job_id": state.job_id,
        "count": len(links),
        "links": links,
    }
