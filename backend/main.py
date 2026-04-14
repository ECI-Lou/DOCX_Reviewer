from __future__ import annotations

import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from .docx_review import ReviewCancelled, review_translation_document
from .providers import ProviderError, ProviderRequest, debug_jan_connection

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
RUN_ROOT = WORKSPACE_ROOT / "runs"
PORTAL_HTML = WORKSPACE_ROOT / "Portal.html"

RUN_ROOT.mkdir(parents=True, exist_ok=True)


@dataclass(slots=True)
class JobRecord:
    job_id: str
    status: str
    provider: str
    source_name: str
    target_name: str
    download_name: str
    job_dir: Path
    source_path: Path
    target_path: Path
    output_docx: Path
    created_at: str
    updated_at: str
    progress_current: int = 0
    progress_total: int = 0
    progress_percent: float = 0.0
    message: str = "Queued"
    total_tokens: int = 0
    changed_paragraphs: int = 0
    total_paragraphs: int = 0
    elapsed_ms: int = 0
    error: str = ""
    cancel_requested: bool = False

    def to_public(self) -> dict[str, Any]:
        payload = {
            "jobId": self.job_id,
            "status": self.status,
            "provider": self.provider,
            "sourceName": self.source_name,
            "targetName": self.target_name,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "progressCurrent": self.progress_current,
            "progressTotal": self.progress_total,
            "progressPercent": self.progress_percent,
            "message": self.message,
            "tokensConsumed": self.total_tokens,
            "changedParagraphs": self.changed_paragraphs,
            "totalParagraphs": self.total_paragraphs,
            "elapsedMs": self.elapsed_ms,
            "elapsedSeconds": round(self.elapsed_ms / 1000, 2),
            "error": self.error,
            "cancelRequested": self.cancel_requested,
            "downloadFilename": self.download_name,
        }
        if self.status == "completed":
            payload["downloadUrl"] = f"/api/download/{self.job_id}"
        return payload


JOB_STORE: dict[str, JobRecord] = {}
JOB_LOCK = threading.Lock()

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
) -> dict[str, Any]:
    _ensure_docx_upload(source_file, field_name="source_file")
    _ensure_docx_upload(target_file, field_name="target_file")

    job_id = uuid.uuid4().hex
    job_dir = RUN_ROOT / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    source_name = source_file.filename or "source.docx"
    target_name = target_file.filename or "target.docx"
    source_path = job_dir / "source.docx"
    target_path = job_dir / "target.docx"
    download_name = _build_download_filename(target_name)
    output_path = job_dir / download_name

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

    now = _now_iso()
    record = JobRecord(
        job_id=job_id,
        status="queued",
        provider=provider_name,
        source_name=source_name,
        target_name=target_name,
        download_name=download_name,
        job_dir=job_dir,
        source_path=source_path,
        target_path=target_path,
        output_docx=output_path,
        created_at=now,
        updated_at=now,
        message="Queued",
    )

    with JOB_LOCK:
        JOB_STORE[job_id] = record

    worker = threading.Thread(
        target=_run_review_job,
        kwargs={
            "job_id": job_id,
            "provider_config": provider_config,
            "role_prompt": role_prompt,
            "format_prompt": format_prompt,
        },
        daemon=True,
    )
    worker.start()

    return {
        "jobId": job_id,
        "status": "queued",
        "statusUrl": f"/api/review/{job_id}",
        "message": "Review job queued.",
    }


@app.get("/api/review/{job_id}")
def review_status(job_id: str) -> dict[str, Any]:
    with JOB_LOCK:
        record = JOB_STORE.get(job_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Review job not found.")
        return record.to_public()


@app.post("/api/review/{job_id}/cancel")
def cancel_review(job_id: str) -> dict[str, Any]:
    with JOB_LOCK:
        record = JOB_STORE.get(job_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Review job not found.")

        if record.status in {"completed", "failed", "cancelled"}:
            return record.to_public()

        record.cancel_requested = True
        record.message = "Cancel requested. Waiting for current step to finish."
        record.updated_at = _now_iso()
        return record.to_public()


@app.get("/api/history")
def review_history(limit: int = Query(20, ge=1, le=200)) -> dict[str, Any]:
    with JOB_LOCK:
        records = sorted(JOB_STORE.values(), key=lambda item: item.created_at, reverse=True)[:limit]
        return {
            "items": [record.to_public() for record in records],
            "count": len(records),
        }


@app.get("/api/download/{job_id}")
def download(job_id: str) -> FileResponse:
    with JOB_LOCK:
        record = JOB_STORE.get(job_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Review result not found.")
        if record.status != "completed":
            raise HTTPException(status_code=409, detail="Review is not completed yet.")
        output_docx = record.output_docx
        download_name = record.download_name

    if not output_docx.exists():
        raise HTTPException(status_code=404, detail="Output file not found on server.")

    return FileResponse(
        path=output_docx,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=download_name,
    )


def _run_review_job(job_id: str, provider_config: ProviderRequest, role_prompt: str, format_prompt: str) -> None:
    started_at = time.perf_counter()

    with JOB_LOCK:
        record = JOB_STORE.get(job_id)
    if record is None:
        return

    if record.cancel_requested:
        _update_job(
            job_id,
            status="cancelled",
            message="Review cancelled",
            elapsed_ms=0,
            error="Cancelled by user.",
        )
        return

    _update_job(job_id, status="running", message="Review running")

    def is_cancel_requested() -> bool:
        with JOB_LOCK:
            latest = JOB_STORE.get(job_id)
            return bool(latest and latest.cancel_requested)

    def on_progress(current: int, total: int) -> None:
        if is_cancel_requested():
            raise ReviewCancelled("Review cancelled by user.")
        percent = round((current * 100 / total), 2) if total > 0 else 0.0
        _update_job(
            job_id,
            progress_current=current,
            progress_total=total,
            progress_percent=percent,
            message=f"Review running ({current}/{total})",
        )

    try:
        result = review_translation_document(
            source_docx=record.source_path,
            target_docx=record.target_path,
            output_docx=record.output_docx,
            provider_config=provider_config,
            role_prompt=role_prompt,
            format_prompt=format_prompt,
            reviewer="AI Reviewer",
            progress_callback=on_progress,
            cancel_callback=is_cancel_requested,
        )
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        _update_job(
            job_id,
            status="completed",
            message="Review complete",
            progress_current=result.total_paragraphs,
            progress_total=result.total_paragraphs,
            progress_percent=100.0,
            total_tokens=result.total_tokens,
            changed_paragraphs=result.changed_paragraphs,
            total_paragraphs=result.total_paragraphs,
            elapsed_ms=elapsed_ms,
            error="",
            cancel_requested=False,
        )
    except ReviewCancelled as exc:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        _update_job(
            job_id,
            status="cancelled",
            message="Review cancelled",
            elapsed_ms=elapsed_ms,
            error=str(exc),
        )
    except ProviderError as exc:
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        if is_cancel_requested():
            _update_job(
                job_id,
                status="cancelled",
                message="Review cancelled",
                elapsed_ms=elapsed_ms,
                error="Review cancelled by user.",
            )
            return
        _update_job(
            job_id,
            status="failed",
            message="Review failed",
            elapsed_ms=elapsed_ms,
            error=str(exc),
        )
    except Exception as exc:  # pragma: no cover - defensive catch for runtime worker errors
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        if is_cancel_requested():
            _update_job(
                job_id,
                status="cancelled",
                message="Review cancelled",
                elapsed_ms=elapsed_ms,
                error="Review cancelled by user.",
            )
            return
        _update_job(
            job_id,
            status="failed",
            message="Review failed",
            elapsed_ms=elapsed_ms,
            error=f"Unexpected error: {exc}",
        )


def _update_job(job_id: str, **changes: Any) -> None:
    with JOB_LOCK:
        record = JOB_STORE.get(job_id)
        if record is None:
            return
        for key, value in changes.items():
            if hasattr(record, key):
                setattr(record, key, value)
        record.updated_at = _now_iso()


def _build_download_filename(target_filename: str) -> str:
    stem = Path(target_filename).stem or "revised_target"
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._")
    if not safe_stem:
        safe_stem = "revised_target"
    suffix = datetime.now().strftime("%Y%m%d%H%M%S")
    return f"{safe_stem}_{suffix}.docx"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _ensure_docx_upload(upload: UploadFile, field_name: str) -> None:
    name = (upload.filename or "").lower()
    if not name.endswith(".docx"):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a .docx file.")


def _save_upload_file(upload: UploadFile, destination: Path) -> None:
    with destination.open("wb") as file_object:
        shutil.copyfileobj(upload.file, file_object)
