"""OriginCheck API + static frontend.

POST /api/scans            upload a file (or paste text) -> {id}
GET  /api/scans/{id}       status / progress / full report
GET  /api/scans            history
DELETE /api/scans/{id}
GET  /api/health           which search provider + detector are configured
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import ai_detect, models, plagiarism, search, store
from .config import BASE_DIR, settings
from .extract import ExtractionError, clean_text, extract_text
from .textutil import analyze

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("origincheck")

app = FastAPI(title="OriginCheck", version="0.1.0")
_jobs = ThreadPoolExecutor(max_workers=1)  # one scan at a time keeps RAM predictable
store.mark_interrupted()


def _bool(v: str | None, default: bool) -> bool:
    return default if v is None else v.lower() in {"1", "true", "on", "yes"}


@app.get("/api/health")
def health():
    return {
        "search_provider": search.active_web_provider(),
        "ai_detector": settings.ai_detector,
        "ai_model": settings.ai_model if settings.ai_detector == "desklib" else settings.ppl_model,
        "models_loaded": models.loaded(),
        "repository_docs": store.repository_count(),
        "max_upload_mb": settings.max_upload_mb,
    }


@app.post("/api/scans")
async def create_scan(
    file: UploadFile | None = File(None),
    text: str | None = Form(None),
    title: str | None = Form(None),
    use_web: str | None = Form(None),
    use_scholarly: str | None = Form(None),
    use_repository: str | None = Form(None),
    save_to_repository: str | None = Form(None),
    exclude_quotes: str | None = Form(None),
    exclude_bibliography: str | None = Form(None),
    semantic: str | None = Form(None),
    run_ai: str | None = Form(None),
):
    if file is not None and file.filename:
        data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
        if len(data) > settings.max_upload_mb * 1024 * 1024:
            raise HTTPException(413, f"File is larger than {settings.max_upload_mb} MB.")
        try:
            body = extract_text(file.filename, data)
        except ExtractionError as exc:
            raise HTTPException(422, str(exc)) from exc
        name = file.filename
    elif text and text.strip():
        body = clean_text(text)
        name = (title or "").strip() or "Pasted text"
    else:
        raise HTTPException(400, "Upload a file or paste some text.")

    if len(body.split()) < 20:
        raise HTTPException(422, "The document is too short to check (need at least 20 words).")

    options = {
        "use_web": _bool(use_web, True),
        "use_scholarly": _bool(use_scholarly, True),
        "use_repository": _bool(use_repository, True),
        "save_to_repository": _bool(save_to_repository, False),
        "exclude_quotes": _bool(exclude_quotes, True),
        "exclude_bibliography": _bool(exclude_bibliography, True),
        "semantic": _bool(semantic, True),
        "run_ai": _bool(run_ai, True),
    }
    scan_id = uuid.uuid4().hex[:12]
    store.create_scan(scan_id, name, options)
    _jobs.submit(_run_scan, scan_id, name, body, options)
    return {"id": scan_id}


def _run_scan(scan_id: str, name: str, text: str, options: dict) -> None:
    t0 = time.time()
    state = {"plag": (0.0, ""), "ai": (0.0, "")}
    lock = threading.Lock()

    def reporter(key: str):
        def cb(stage: str, pct: float):
            with lock:
                state[key] = (pct, stage)
                parts = [state[k] for k in ("plag", "ai") if k == "plag" or options["run_ai"]]
                overall = sum(p for p, _ in parts) / len(parts)
                store.update_scan(scan_id, stage=stage, progress=round(min(overall, 99), 1))
        return cb

    try:
        store.update_scan(scan_id, status="running", stage="Reading document", progress=2)
        doc = analyze(text, options["exclude_quotes"], options["exclude_bibliography"])
        store.update_scan(scan_id, word_count=doc.word_count)
        repo = store.repository_docs(scan_id) if options["use_repository"] else []

        # network-bound plagiarism and CPU-bound AI detection run side by side
        with ThreadPoolExecutor(2) as pool:
            f_plag = pool.submit(plagiarism.check, doc, options, repo, reporter("plag"))
            f_ai = pool.submit(ai_detect.analyze, doc, reporter("ai")) if options["run_ai"] else None
            similarity = f_plag.result()
            ai = f_ai.result() if f_ai else {"available": False, "reason": "AI detection was turned off."}

        if options["save_to_repository"]:
            store.add_to_repository(scan_id, name, text)

        result = {
            "filename": name,
            "text": text,
            "word_count": doc.word_count,
            "character_count": len(text),
            "sentence_count": len(doc.sentences),
            "bibliography_start": doc.bibliography_start,
            "quote_spans": doc.quote_spans,
            "similarity": similarity,
            "ai": ai,
            "options": options,
            "elapsed_seconds": round(time.time() - t0, 1),
        }
        store.update_scan(scan_id, status="done", stage="Complete", progress=100, result=result,
                          similarity=similarity["score"], ai_score=ai.get("score") if ai.get("available") else None)
        log.info("scan %s done in %.1fs: similarity %.1f%%, ai %s", scan_id, time.time() - t0,
                 similarity["score"], ai.get("score"))
    except Exception as exc:
        log.exception("scan %s failed", scan_id)
        store.update_scan(scan_id, status="error", stage="Failed", error=str(exc))


@app.get("/api/scans")
def list_scans():
    return store.list_scans()


@app.get("/api/scans/{scan_id}")
def get_scan(scan_id: str):
    scan = store.get_scan(scan_id)
    if not scan:
        raise HTTPException(404, "Scan not found.")
    return scan


@app.delete("/api/scans/{scan_id}")
def delete_scan(scan_id: str):
    if not store.delete_scan(scan_id):
        raise HTTPException(404, "Scan not found.")
    return {"ok": True}


STATIC = BASE_DIR / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(Path(STATIC) / "index.html")
