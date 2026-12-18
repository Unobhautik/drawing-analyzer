"""HTTP API. Run with: uvicorn app.main:app"""
from __future__ import annotations

import hashlib
import logging
import shutil
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import filestore
from . import models as m
from .config import CORS_ORIGINS, INLINE_JOBS, WEB_URL, MAX_UPLOAD_MB, SAMPLES_DIR, TILE_DIR, UPLOAD_DIR
from .db import SessionLocal, get_session, init_db
from .jobs import claim, enqueue, run_job
from .pipeline.loaders import detect_type

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(_app):
    init_db()
    yield


app = FastAPI(title="Drawing Analyzer", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"])


@app.get("/tiles/{path:path}")
def tile(path: str):
    """Deep zoom tiles. A route rather than StaticFiles so a tile can be pulled
    from the shared file store when this instance has not seen it yet."""
    f = (TILE_DIR / path).resolve()
    if not f.is_relative_to(TILE_DIR) or not filestore.ensure(f) or not f.is_file():
        raise HTTPException(404, "no such tile")
    return FileResponse(f, headers={"Cache-Control": "public, max-age=86400"})


def run_queued_job():
    """With INLINE_JOBS=1 (serverless hosting, no worker process) the read
    endpoints the UI polls each run one queued job before answering. SKIP
    LOCKED in claim() keeps two polls from taking the same job."""
    if not INLINE_JOBS:
        return
    with SessionLocal() as s:
        job = claim(s)
        if job is not None:
            run_job(s, job)

ALLOWED = {".pdf", ".svg", ".dxf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/", include_in_schema=False)
def root():
    # The API has no page of its own. When it runs as a separate host, send
    # visitors to the web app instead of a bare 404.
    if WEB_URL:
        return RedirectResponse(WEB_URL)
    return {"service": "drawing-analyzer api", "health": "/api/health", "docs": "/docs"}


# ---------------------------------------------------------------------------
# serializers
# ---------------------------------------------------------------------------
def job_out(j: m.Job | None) -> dict | None:
    if j is None:
        return None
    return {"id": j.id, "kind": j.kind, "status": j.status, "attempts": j.attempts, "progress": j.progress,
            "run_after": j.run_after, "last_error": (j.last_error or "").split("\n")[0] or None,
            "updated_at": j.updated_at}


def doc_out(d: m.Document, job: m.Job | None = None) -> dict:
    return {"id": d.id, "name": d.name, "filename": d.filename, "file_type": d.file_type, "status": d.status,
            "part_number": d.part_number, "revision": d.revision, "warnings": d.warnings,
            "size_bytes": d.size_bytes, "created_at": d.created_at, "job": job_out(job)}


def sheet_out(sh: m.Sheet) -> dict:
    return {"index": sh.index, "kind": sh.kind, "width": sh.width, "height": sh.height, "units": sh.units,
            "mm_per_unit": sh.mm_per_unit, "render_scale": sh.render_scale,
            "image_width": sh.image_width, "image_height": sh.image_height,
            "dzi_url": f"/tiles/{sh.document_id}/sheet_{sh.index}.dzi"}


def field_out(f: m.TitleBlockField) -> dict:
    return {"id": f.id, "key": f.key, "value": f.value, "ai_value": f.ai_value, "sheet": f.sheet_index,
            "bbox": f.bbox, "method": f.method, "confidence": f.confidence, "source_ref": f.source_ref,
            "corrected": f.corrected}


def bom_out(r: m.BomItem, doc: m.Document | None = None, parent: m.BomItem | None = None) -> dict:
    out = {"id": r.id, "document_id": r.document_id, "item": r.item, "parent_id": r.parent_id,
           "parent_item": parent.item if parent else None, "part_number": r.part_number,
           "description": r.description, "qty": r.qty, "material": r.material, "ai_values": r.ai_values,
           "sheet": r.sheet_index, "bbox": r.bbox, "cells": r.cells, "balloon": r.balloon, "method": r.method,
           "confidence": r.confidence, "source_ref": r.source_ref, "corrected": r.corrected}
    if doc is not None:
        out["document"] = {"id": doc.id, "name": doc.name, "part_number": doc.part_number, "revision": doc.revision}
    return out


def callout_out(c: m.Callout) -> dict:
    return {"id": c.id, "kind": c.kind, "text": c.text, "ai_text": c.ai_text, "nominal": c.nominal,
            "tol_plus": c.tol_plus, "tol_minus": c.tol_minus, "prefix": c.prefix, "count": c.count,
            "sheet": c.sheet_index, "bbox": c.bbox, "anchor": c.anchor, "method": c.method,
            "confidence": c.confidence, "corrected": c.corrected}


def latest_job(s: Session, **where) -> m.Job | None:
    q = select(m.Job)
    for k, v in where.items():
        q = q.where(getattr(m.Job, k) == v)
    return s.scalars(q.order_by(m.Job.id.desc()).limit(1)).first()


def get_doc(s: Session, doc_id: int) -> m.Document:
    d = s.get(m.Document, doc_id)
    if not d:
        raise HTTPException(404, "document not found")
    return d


# ---------------------------------------------------------------------------
# documents
# ---------------------------------------------------------------------------
@app.post("/api/documents", status_code=201)
def upload(file: UploadFile = File(...), name: str | None = Form(None), s: Session = Depends(get_session)):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED:
        raise HTTPException(400, f"unsupported file type {ext or '(none)'}; use one of {sorted(ALLOWED)}")
    stamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
    dest_dir = UPLOAD_DIR / stamp
    dest_dir.mkdir(parents=True)
    dest = dest_dir / Path(file.filename).name
    h = hashlib.sha256()
    size = 0
    with dest.open("wb") as out:
        while chunk := file.file.read(1 << 20):
            size += len(chunk)
            if size > MAX_UPLOAD_MB << 20:
                out.close()
                shutil.rmtree(dest_dir, ignore_errors=True)
                raise HTTPException(413, f"file is over {MAX_UPLOAD_MB} MB")
            h.update(chunk)
            out.write(chunk)
    filestore.save(dest)
    doc = m.Document(name=name or Path(file.filename).stem, filename=Path(file.filename).name,
                     file_path=str(dest), file_type=detect_type(dest), sha256=h.hexdigest(), size_bytes=size)
    s.add(doc)
    s.flush()
    job = enqueue(s, "analyze", document_id=doc.id)
    s.commit()
    return doc_out(doc, job)


# ---------------------------------------------------------------------------
# sample pairs, so a reviewer can try the app without hunting for files
# ---------------------------------------------------------------------------
SAMPLE_PAIRS = {
    "bracket": ("Bracket, vector PDF", "bracket/BR-1042_revA.pdf", "bracket/BR-1042_revB.pdf"),
    "bracket-dxf": ("Bracket, DXF", "bracket/BR-1042_revA.dxf", "bracket/BR-1042_revB.dxf"),
    "gearbox": ("Gearbox assembly, 2 sheets", "gearbox/GB-3000_revA.pdf", "gearbox/GB-3000_revB.pdf"),
    "flange-scan": ("Flange, scanned TIFF", "flange/FL-2210_revA_scan.tif", "flange/FL-2210_revB_scan.tif"),
    "floorplancad": ("FloorPlanCAD sheet, PNG", "floorplancad/fpc_0001-0023_revA.png",
                     "floorplancad/fpc_0001-0023_revB.png"),
}


@app.get("/api/samples")
def list_samples():
    return [{"key": k, "label": label, "files": [Path(a).name, Path(b).name]}
            for k, (label, a, b) in SAMPLE_PAIRS.items() if (SAMPLES_DIR / a).exists()]


@app.get("/api/samples/{key}/{which}")
def sample_file(key: str, which: str):
    pair = SAMPLE_PAIRS.get(key)
    if not pair or which not in ("a", "b"):
        raise HTTPException(404, "no such sample")
    path = SAMPLES_DIR / pair[1 if which == "a" else 2]
    return FileResponse(path, filename=path.name)


@app.post("/api/samples/{key}", status_code=201)
def load_sample(key: str, s: Session = Depends(get_session)):
    """Upload both revisions of a sample pair and queue the comparison."""
    pair = SAMPLE_PAIRS.get(key)
    if not pair or not (SAMPLES_DIR / pair[1]).exists():
        raise HTTPException(404, "no such sample")
    docs = []
    for rel in pair[1:]:
        src = SAMPLES_DIR / rel
        dest_dir = UPLOAD_DIR / datetime.now().strftime("%Y%m%d%H%M%S%f")
        dest_dir.mkdir(parents=True)
        dest = dest_dir / src.name
        shutil.copyfile(src, dest)
        filestore.save(dest)
        data = dest.read_bytes()
        doc = m.Document(name=src.stem, filename=src.name, file_path=str(dest), file_type=detect_type(dest),
                         sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
        s.add(doc)
        s.flush()
        enqueue(s, "analyze", document_id=doc.id)
        docs.append(doc)
    d = m.DiffRun(doc_a_id=docs[0].id, doc_b_id=docs[1].id)
    s.add(d)
    s.flush()
    enqueue(s, "diff", diff_id=d.id)
    s.commit()
    return diff_out(d, s, full=False)


@app.get("/api/documents")
def list_documents(s: Session = Depends(get_session)):
    run_queued_job()
    docs = s.scalars(select(m.Document).order_by(m.Document.id.desc())).all()
    return [doc_out(d, latest_job(s, document_id=d.id)) for d in docs]


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: int, s: Session = Depends(get_session)):
    run_queued_job()
    d = get_doc(s, doc_id)
    out = doc_out(d, latest_job(s, document_id=d.id))
    out["sheets"] = [sheet_out(sh) for sh in d.sheets]
    out["title_block"] = [field_out(f) for f in s.scalars(
        select(m.TitleBlockField).where(m.TitleBlockField.document_id == d.id).order_by(m.TitleBlockField.id))]
    rows = list(s.scalars(select(m.BomItem).where(m.BomItem.document_id == d.id).order_by(m.BomItem.id)))
    by_id = {r.id: r for r in rows}
    out["bom"] = [bom_out(r, parent=by_id.get(r.parent_id)) for r in rows]
    out["callouts"] = [callout_out(c) for c in s.scalars(
        select(m.Callout).where(m.Callout.document_id == d.id).order_by(m.Callout.id))]
    return out


@app.get("/api/documents/{doc_id}/file")
def get_file(doc_id: int, s: Session = Depends(get_session)):
    d = get_doc(s, doc_id)
    filestore.ensure(d.file_path)
    return FileResponse(d.file_path, filename=d.filename)


@app.delete("/api/documents/{doc_id}", status_code=204)
def delete_document(doc_id: int, s: Session = Depends(get_session)):
    d = get_doc(s, doc_id)
    s.delete(d)
    s.commit()


@app.post("/api/documents/{doc_id}/reprocess", status_code=202)
def reprocess(doc_id: int, s: Session = Depends(get_session)):
    """Run extraction again from scratch (a fresh job, so no checkpoints are reused).
    Corrections made by hand are replaced, the audit log keeps the history."""
    d = get_doc(s, doc_id)
    d.status = "queued"
    job = enqueue(s, "analyze", document_id=d.id)
    s.commit()
    return doc_out(d, job)


@app.get("/api/documents/{doc_id}/audit")
def audit(doc_id: int, s: Session = Depends(get_session)):
    get_doc(s, doc_id)
    rows = s.scalars(select(m.AuditLog).where(m.AuditLog.document_id == doc_id).order_by(m.AuditLog.id.desc()))
    return [{"id": a.id, "entity": a.entity, "entity_id": a.entity_id, "field": a.field, "old_value": a.old_value,
             "new_value": a.new_value, "user": a.user, "reason": a.reason, "created_at": a.created_at} for a in rows]


@app.get("/api/documents/{doc_id}/llm-calls")
def llm_calls(doc_id: int, s: Session = Depends(get_session)):
    rows = s.scalars(select(m.LlmCall).where(m.LlmCall.document_id == doc_id).order_by(m.LlmCall.id))
    return [{"id": c.id, "sheet": c.sheet_index, "purpose": c.purpose, "provider": c.provider, "model": c.model,
             "prompt_hash": c.prompt_hash, "status": c.status, "cached": c.cached, "latency_ms": c.latency_ms,
             "bbox": c.bbox, "response": c.response, "created_at": c.created_at} for c in rows]


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------
@app.get("/api/jobs")
def list_jobs(status: str | None = None, s: Session = Depends(get_session)):
    q = select(m.Job).order_by(m.Job.id.desc()).limit(200)
    if status:
        q = q.where(m.Job.status == status)
    return [job_out(j) | {"document_id": j.document_id, "diff_id": j.diff_id} for j in s.scalars(q)]


@app.post("/api/jobs/{job_id}/retry")
def retry_job(job_id: int, s: Session = Depends(get_session)):
    j = s.get(m.Job, job_id)
    if not j:
        raise HTTPException(404, "job not found")
    if j.status in ("queued", "running"):
        raise HTTPException(409, f"job is {j.status}")
    j.status, j.attempts, j.run_after, j.last_error = "queued", 0, datetime.now().astimezone(), None
    if j.document_id:
        s.get(m.Document, j.document_id).status = "queued"
    s.commit()
    return job_out(j)


# ---------------------------------------------------------------------------
# parts list search across documents
# ---------------------------------------------------------------------------
@app.get("/api/bom")
def search_bom(part_number: str | None = None, material: str | None = None, parent: str | None = None,
               q: str | None = None, document_id: int | None = None, revision: str | None = None,
               limit: int = Query(200, le=1000), offset: int = 0, s: Session = Depends(get_session)):
    """Filter parts list rows across every processed drawing.

    part_number and material are case insensitive substring matches. parent
    takes either an item number ("2") or a part number of the parent row and
    returns its children. q searches part number, description and material."""
    Parent = m.BomItem.__table__.alias("parent")
    stmt = (select(m.BomItem, m.Document).join(m.Document, m.Document.id == m.BomItem.document_id)
            .outerjoin(Parent, Parent.c.id == m.BomItem.parent_id))
    if part_number:
        stmt = stmt.where(m.BomItem.part_number.ilike(f"%{part_number}%"))
    if material:
        stmt = stmt.where(m.BomItem.material.ilike(f"%{material}%"))
    if parent:
        stmt = stmt.where(or_(Parent.c.item == parent, Parent.c.part_number.ilike(parent)))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(m.BomItem.part_number.ilike(like), m.BomItem.description.ilike(like),
                              m.BomItem.material.ilike(like)))
    if document_id:
        stmt = stmt.where(m.BomItem.document_id == document_id)
    if revision:
        stmt = stmt.where(func.upper(m.Document.revision) == revision.upper())
    total = s.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = s.execute(stmt.order_by(m.BomItem.document_id, m.BomItem.id).limit(limit).offset(offset)).all()
    parents = {p.id: p for p in s.scalars(select(m.BomItem).where(
        m.BomItem.id.in_([r.parent_id for r, _ in rows if r.parent_id])))}
    return {"total": total, "items": [bom_out(r, d, parents.get(r.parent_id)) for r, d in rows]}


# ---------------------------------------------------------------------------
# corrections
# ---------------------------------------------------------------------------
class FieldEdit(BaseModel):
    value: str | None
    user: str = "anonymous"
    reason: str | None = None


class BomEdit(BaseModel):
    part_number: str | None = None
    description: str | None = None
    qty: int | None = None
    material: str | None = None
    user: str = "anonymous"
    reason: str | None = None


class CalloutEdit(BaseModel):
    text: str
    user: str = "anonymous"
    reason: str | None = None


def _audit(s, doc_id, entity, entity_id, field, old, new, user, reason):
    s.add(m.AuditLog(document_id=doc_id, entity=entity, entity_id=entity_id, field=field,
                     old_value=None if old is None else str(old), new_value=None if new is None else str(new),
                     user=user or "anonymous", reason=reason))


@app.patch("/api/title-block/{field_id}")
def edit_title_block(field_id: int, body: FieldEdit, s: Session = Depends(get_session)):
    f = s.get(m.TitleBlockField, field_id)
    if not f:
        raise HTTPException(404, "field not found")
    if f.value != body.value:
        _audit(s, f.document_id, "title_block", f.id, f.key, f.value, body.value, body.user, body.reason)
        f.value = body.value
        f.corrected = body.value != f.ai_value
        doc = s.get(m.Document, f.document_id)
        if f.key in ("part_number", "revision"):
            setattr(doc, f.key, body.value)
    s.commit()
    return field_out(f)


@app.patch("/api/bom/{item_id}")
def edit_bom(item_id: int, body: BomEdit, s: Session = Depends(get_session)):
    r = s.get(m.BomItem, item_id)
    if not r:
        raise HTTPException(404, "row not found")
    for k in body.model_fields_set - {"user", "reason"}:
        new = getattr(body, k)
        if getattr(r, k) != new:
            _audit(s, r.document_id, "bom_item", r.id, k, getattr(r, k), new, body.user, body.reason)
            setattr(r, k, new)
    r.corrected = any(getattr(r, k) != r.ai_values.get(k) for k in ("part_number", "description", "qty", "material"))
    s.commit()
    return bom_out(r)


@app.patch("/api/callouts/{callout_id}")
def edit_callout(callout_id: int, body: CalloutEdit, s: Session = Depends(get_session)):
    from .pipeline.callouts import classify

    c = s.get(m.Callout, callout_id)
    if not c:
        raise HTTPException(404, "callout not found")
    if c.text != body.text:
        _audit(s, c.document_id, "callout", c.id, "text", c.text, body.text, body.user, body.reason)
        c.text = body.text
        info = classify(body.text) or {}
        for k in ("nominal", "tol_plus", "tol_minus", "count", "prefix"):
            setattr(c, k, info.get(k))
        c.corrected = c.text != c.ai_text
    s.commit()
    return callout_out(c)


# ---------------------------------------------------------------------------
# revision diff
# ---------------------------------------------------------------------------
class DiffRequest(BaseModel):
    doc_a: int
    doc_b: int


def diff_out(d: m.DiffRun, s: Session, full: bool = True) -> dict:
    a, b = s.get(m.Document, d.doc_a_id), s.get(m.Document, d.doc_b_id)
    out = {"id": d.id, "status": d.status, "created_at": d.created_at, "summary": d.summary,
           "doc_a": doc_out(a), "doc_b": doc_out(b), "job": job_out(latest_job(s, diff_id=d.id))}
    if full:
        out["result"] = d.result
        out["sheets_a"] = [sheet_out(sh) for sh in a.sheets]
        out["sheets_b"] = [sheet_out(sh) for sh in b.sheets]
    return out


@app.post("/api/diffs", status_code=201)
def create_diff(body: DiffRequest, s: Session = Depends(get_session)):
    get_doc(s, body.doc_a)
    get_doc(s, body.doc_b)
    d = m.DiffRun(doc_a_id=body.doc_a, doc_b_id=body.doc_b)
    s.add(d)
    s.flush()
    enqueue(s, "diff", diff_id=d.id)
    s.commit()
    return diff_out(d, s, full=False)


@app.get("/api/diffs")
def list_diffs(s: Session = Depends(get_session)):
    run_queued_job()
    return [diff_out(d, s, full=False) for d in s.scalars(select(m.DiffRun).order_by(m.DiffRun.id.desc()))]


@app.get("/api/diffs/{diff_id}")
def get_diff(diff_id: int, s: Session = Depends(get_session)):
    run_queued_job()
    d = s.get(m.DiffRun, diff_id)
    if not d:
        raise HTTPException(404, "diff not found")
    return diff_out(d, s)
