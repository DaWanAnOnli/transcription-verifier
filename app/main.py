"""FastAPI app: routes, domain-error → HTTP mapping, static SPA serving."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response

from . import config, db, jobs, models
from .errors import (
    BadSrt,
    ChunkNotFound,
    InvalidInput,
    JobBusy,
    JobNotFound,
    MediaError,
    NotAllFinished,
    VerbatimError,
)

STATIC_DIR = Path(__file__).parent / "static"

_ERROR_STATUS: list[tuple[type[VerbatimError], int]] = [
    (JobNotFound, 404),
    (ChunkNotFound, 404),
    (BadSrt, 400),
    (NotAllFinished, 409),
    (JobBusy, 409),
    (InvalidInput, 422),
    (MediaError, 500),
]


def create_app() -> FastAPI:
    db.migrate()
    app = FastAPI(title="Verbatim", docs_url="/api/docs", openapi_url="/api/openapi.json")

    @app.exception_handler(VerbatimError)
    async def _domain_error(_request: Request, exc: VerbatimError):
        status = next((s for t, s in _ERROR_STATUS if isinstance(exc, t)), 500)
        return JSONResponse(status_code=status, content={"detail": str(exc)})

    # ------------------------------------------------------------- jobs

    @app.post("/api/jobs", status_code=202, response_model=models.JobCreated)
    def create_job(
        srt: UploadFile = File(...),
        media: UploadFile = File(...),
        name: str = Form(""),
        window_seconds: int = Form(config.DEFAULT_WINDOW_SECONDS),
    ):
        srt_data = srt.file.read()  # SRT files are small; read fully
        job_id = jobs.create_job(
            name=name.strip() or Path(media.filename or "").stem or "Untitled job",
            window_seconds=window_seconds,
            srt_filename=srt.filename or "subtitles.srt",
            srt_data=srt_data,
            media_filename=media.filename or "media",
            media_stream=media.file,  # spooled by starlette; streamed to disk
        )
        return models.JobCreated(id=job_id, status="processing")

    @app.get("/api/jobs", response_model=list[models.JobSummary])
    def list_jobs():
        return jobs.list_jobs()

    @app.get("/api/jobs/{job_id}", response_model=models.JobDetail)
    def get_job(job_id: str):
        return jobs.get_job_detail(job_id)

    @app.delete("/api/jobs/{job_id}", status_code=204)
    def delete_job(job_id: str):
        jobs.delete_job(job_id)
        return Response(status_code=204)

    @app.post("/api/jobs/{job_id}/reprocess", status_code=202, response_model=models.JobCreated)
    def reprocess_job(job_id: str):
        jobs.reprocess_job(job_id)
        return models.JobCreated(id=job_id, status="processing")

    # ------------------------------------------------------- static / SPA

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/{path:path}", include_in_schema=False)
    def spa_fallback(path: str):
        """Serve real static files; anything else (non-API) gets the SPA shell."""
        if path.startswith("api/"):
            raise HTTPException(status_code=404, detail="not found")
        candidate = (STATIC_DIR / path).resolve()
        static_root = STATIC_DIR.resolve()
        if candidate.is_file() and static_root in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()
