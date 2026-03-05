from __future__ import annotations

import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from .docx_review import review_translation_document
from .providers import ProviderError, ProviderRequest, debug_jan_connection

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
RUN_ROOT = WORKSPACE_ROOT / "runs"
PORTAL_HTML = WORKSPACE_ROOT / "Portal.html"

RUN_ROOT.mkdir(parents=True, exist_ok=True)


@dataclass(slots=True)
class JobRecord:
    output_docx: Path
    total_tokens: int
    changed_paragraphs: int
    total_paragraphs: int


JOB_STORE: dict[str, JobRecord] = {}

app = FastAPI(title="AI Reviewer Backend", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def portal():
    if not PORTAL_HTML.exists():
        return JSONResponse(status_code=404, content={"error": "Portal.html not found."})
    return FileResponse(PORTAL_HTML)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/debug/jan")
async def debug_jan(
    api_url: str = Form(""),
    api_key: str = Form(""),
    model_id: str = Form(""),
    timeout_seconds: int = Form(20),
) -> dict[str, Any]:
    try:
        return debug_jan_connection(
            api_url=(api_url or "").strip(),
            api_key=(api_key or "").strip(),
            model_id=(model_id or "").strip(),
            timeout_seconds=max(5, min(120, int(timeout_seconds))),
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Jan debug failed: {exc}") from exc


@app.post("/api/review")
async def review(
    source_file: UploadFile = File(...),
    target_file: UploadFile = File(...),
    provider: str = Form(...),
    model_id: str = Form(""),
    api_url: str = Form(""),
    api_key: str = Form(""),
    local_mode: str = Form("ollama"),
    openrouter_mode: str = Form("auto"),
    role_prompt: str = Form(""),
    format_prompt: str = Form(""),
) -> dict[str, str | int | float]:
    _ensure_docx_upload(source_file, field_name="source_file")
    _ensure_docx_upload(target_file, field_name="target_file")

    job_id = uuid.uuid4().hex
    job_dir = RUN_ROOT / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    source_path = job_dir / "source.docx"
    target_path = job_dir / "target.docx"
    output_path = job_dir / "revised_target.docx"

    _save_upload_file(source_file, source_path)
    _save_upload_file(target_file, target_path)

    provider_name = (provider or "").strip().lower()
    provider_config = ProviderRequest(
        provider=provider_name,
        model_id=(model_id or "").strip(),
        api_url=(api_url or "").strip(),
        api_key=(api_key or "").strip(),
        local_mode=(local_mode or "ollama").strip().lower(),
        openrouter_mode=(openrouter_mode or "auto").strip().lower(),
    )

    started_at = time.perf_counter()

    try:
        result = review_translation_document(
            source_docx=source_path,
            target_docx=target_path,
            output_docx=output_path,
            provider_config=provider_config,
            role_prompt=role_prompt,
            format_prompt=format_prompt,
            reviewer="AI Reviewer",
        )
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - defensive catch for runtime API errors
        raise HTTPException(status_code=500, detail=f"Review pipeline failed: {exc}") from exc

    elapsed_ms = int((time.perf_counter() - started_at) * 1000)

    JOB_STORE[job_id] = JobRecord(
        output_docx=result.output_docx,
        total_tokens=result.total_tokens,
        changed_paragraphs=result.changed_paragraphs,
        total_paragraphs=result.total_paragraphs,
    )

    return {
        "jobId": job_id,
        "status": "completed",
        "tokensConsumed": result.total_tokens,
        "changedParagraphs": result.changed_paragraphs,
        "totalParagraphs": result.total_paragraphs,
        "elapsedMs": elapsed_ms,
        "elapsedSeconds": round(elapsed_ms / 1000, 2),
        "downloadUrl": f"/api/download/{job_id}",
    }


@app.get("/api/download/{job_id}")
def download(job_id: str) -> FileResponse:
    record = JOB_STORE.get(job_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Review result not found.")
    if not record.output_docx.exists():
        raise HTTPException(status_code=404, detail="Output file not found on server.")

    return FileResponse(
        path=record.output_docx,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=f"revised_{job_id}.docx",
    )


def _ensure_docx_upload(upload: UploadFile, field_name: str) -> None:
    name = (upload.filename or "").lower()
    if not name.endswith(".docx"):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a .docx file.")


def _save_upload_file(upload: UploadFile, destination: Path) -> None:
    with destination.open("wb") as file_object:
        shutil.copyfileobj(upload.file, file_object)