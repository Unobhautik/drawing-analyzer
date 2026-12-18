"""Postgres backed job queue.

No Redis or Celery: a `job` table claimed with FOR UPDATE SKIP LOCKED is plenty
for a few workers, survives restarts, and keeps everything in one database.

An analyze job is split into steps (load, tiles, one per sheet, finalize).
Each finished step is written to `job_step` with its output, so a retry or a
restart continues from the last finished step instead of starting over. If the
LLM providers are all rate limited the job is parked with run_after set to
when the limit resets; it does not count as a failed attempt.
"""
from __future__ import annotations

import logging
import os
import socket
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from . import filestore
from . import models as m
from .config import JOB_MAX_ATTEMPTS, STALE_JOB_MINUTES, TILE_DIR, WORK_DIR
from .pipeline import analyze as an
from .pipeline.diff import diff_documents
from .pipeline.llm import Gateway, RateLimited
from .pipeline.loaders import load_sheets
from .pipeline.serialize import bom_from_dict, bom_to_dict, field_from_dict, field_to_dict
from .pipeline.tiles import make_dzi
from .pipeline.types import BomRow, Callout, DocResult, Field

log = logging.getLogger(__name__)
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"


def utcnow():
    return datetime.now(timezone.utc)


def enqueue(s: Session, kind: str, document_id: int | None = None, diff_id: int | None = None) -> m.Job:
    job = m.Job(kind=kind, document_id=document_id, diff_id=diff_id, status="queued", run_after=utcnow())
    s.add(job)
    s.flush()
    return job


def claim(s: Session, worker: str = WORKER_ID) -> m.Job | None:
    row = s.execute(text("""
        UPDATE job SET status = 'running', locked_by = :w, attempts = attempts + 1, updated_at = now()
        WHERE id = (
            SELECT id FROM job
            WHERE (status IN ('queued', 'parked') AND run_after <= now())
               OR (status = 'running' AND updated_at < now() - make_interval(mins => :stale))
            ORDER BY run_after, id
            FOR UPDATE SKIP LOCKED
            LIMIT 1)
        RETURNING id
    """), {"w": worker, "stale": STALE_JOB_MINUTES}).first()
    s.commit()
    return s.get(m.Job, row[0]) if row else None


def _steps(s: Session, job: m.Job) -> dict[str, dict]:
    return {st.name: st.output for st in s.scalars(select(m.JobStep).where(m.JobStep.job_id == job.id))}


def _done_step(s: Session, job: m.Job, name: str, output: dict):
    s.add(m.JobStep(job_id=job.id, name=name, output=output))
    job.updated_at = utcnow()
    s.commit()


def run_job(s: Session, job: m.Job, gateway: Gateway | None = None) -> None:
    gateway = gateway if gateway is not None else Gateway()
    try:
        if job.kind == "analyze":
            run_analyze(s, job, gateway)
        elif job.kind == "diff":
            run_diff(s, job)
        else:
            raise ValueError(f"unknown job kind {job.kind}")
        job.status = "done"
        job.last_error = None
        s.commit()
    except RateLimited as e:
        s.rollback()
        job.status = "parked"
        job.attempts = max(0, job.attempts - 1)  # waiting on a quota is not a failure
        job.run_after = utcnow() + timedelta(seconds=max(5.0, e.retry_after))
        job.last_error = f"rate limited by {e.provider}, retry in {e.retry_after:.0f}s"
        s.commit()
        log.info("job %s parked: %s", job.id, job.last_error)
    except Exception as e:  # noqa: BLE001
        s.rollback()
        job.last_error = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=5)}"
        if job.attempts >= JOB_MAX_ATTEMPTS:
            job.status = "failed"
            _mark_failed(s, job)
        else:
            job.status = "queued"
            job.run_after = utcnow() + timedelta(seconds=10 * 2 ** job.attempts)
        s.commit()
        log.exception("job %s failed (attempt %s)", job.id, job.attempts)


def _mark_failed(s: Session, job: m.Job):
    if job.document_id:
        doc = s.get(m.Document, job.document_id)
        if doc and doc.status not in ("done", "partial"):
            doc.status = "failed"
    if job.diff_id:
        d = s.get(m.DiffRun, job.diff_id)
        if d:
            d.status = "failed"


# ---------------------------------------------------------------------------
# analyze
# ---------------------------------------------------------------------------
def run_analyze(s: Session, job: m.Job, gateway: Gateway):
    doc = s.get(m.Document, job.document_id)
    doc.status = "processing"
    s.commit()
    steps = _steps(s, job)
    work = WORK_DIR / str(doc.id)
    filestore.ensure(doc.file_path)
    filestore.ensure(work)  # earlier steps may have run on another machine
    work.mkdir(parents=True, exist_ok=True)

    if "load" not in steps:
        sheets = load_sheets(doc.file_path, work)
        for sh in sheets:
            an.save_sheet(sh, work / f"sheet_{sh.index}.raw.json")
        steps["load"] = {"sheets": len(sheets)}
        filestore.save(work)
        _done_step(s, job, "load", steps["load"])
    n = steps["load"]["sheets"]

    if "tiles" not in steps:
        out = []
        for i in range(n):
            sh = an.read_sheet(work / f"sheet_{i}.raw.json")
            dzi, w, h = make_dzi(sh.image_path, TILE_DIR / str(doc.id), f"sheet_{i}")
            out.append({"dzi": str(dzi), "w": w, "h": h})
        steps["tiles"] = {"sheets": out}
        filestore.save(TILE_DIR / str(doc.id))
        _done_step(s, job, "tiles", steps["tiles"])

    failed_sheets = []
    for i in range(n):
        prep = f"prepare:{i}"
        if prep not in steps:
            try:
                sh = an.read_sheet(work / f"sheet_{i}.raw.json")
                an.prepare_sheet(sh)
                an.save_sheet(sh, work / f"sheet_{i}.json")
                filestore.save(work / f"sheet_{i}.json")
                steps[prep] = {"words": len(sh.words), "tables": [t.kind for t in sh.tables]}
            except Exception as e:  # noqa: BLE001
                if job.attempts < JOB_MAX_ATTEMPTS:
                    raise
                steps[prep] = {"error": str(e)}
            _done_step(s, job, prep, steps[prep])
        if "error" in steps[prep]:
            failed_sheets.append(i)
            continue
        name = f"extract:{i}"
        if name not in steps:
            sh = an.read_sheet(work / f"sheet_{i}.json")
            tb, rows = an.extract_sheet(sh)
            calls: list[dict] = []
            tb, rows = an.refine_with_llm(sh, tb, rows, gateway, calls)  # may raise RateLimited -> park
            steps[name] = {"title_block": {k: field_to_dict(f) for k, f in tb.items()},
                           "bom": [bom_to_dict(r) for r in rows], "llm_calls": calls}
            _done_step(s, job, name, steps[name])
        job.progress = {"sheets_done": i + 1, "sheets": n}
        s.commit()

    # finalize: merge sheets and (re)write the extracted rows
    sheets, per_sheet, calls = [], [], []
    for i in range(n):
        if i in failed_sheets:
            continue
        sheets.append(an.read_sheet(work / f"sheet_{i}.json"))
        st = steps[f"extract:{i}"]
        per_sheet.append(({k: field_from_dict(v) for k, v in st["title_block"].items()},
                          [bom_from_dict(r) for r in st["bom"]]))
        calls += st.get("llm_calls", [])
    res = an.finalize(sheets, per_sheet)
    if failed_sheets:
        res.warnings.append(f"sheets {failed_sheets} could not be processed")
    write_results(s, doc, res, steps["tiles"]["sheets"], calls, work)
    doc.status = "partial" if failed_sheets else "done"
    s.commit()


def write_results(s: Session, doc: m.Document, res: DocResult, tiles: list[dict], calls: list[dict], work: Path):
    for model in (m.TitleBlockField, m.BomItem, m.Callout, m.Sheet, m.LlmCall):
        s.execute(delete(model).where(model.document_id == doc.id))
    by_index = {sh.index: sh for sh in res.sheets}
    for i, t in enumerate(tiles):
        sh = by_index.get(i) or an.read_sheet(work / f"sheet_{i}.raw.json")
        s.add(m.Sheet(document_id=doc.id, index=i, kind=sh.kind, width=sh.width, height=sh.height, units=sh.units,
                      mm_per_unit=sh.mm_per_unit, render_scale=sh.render_scale, image_width=t["w"],
                      image_height=t["h"], image_path=sh.image_path, dzi_path=t["dzi"],
                      data_path=str(work / f"sheet_{i}.json")))
    for f in res.title_block.values():
        s.add(m.TitleBlockField(document_id=doc.id, key=f.key, value=f.value, ai_value=f.value,
                                sheet_index=f.sheet, bbox=list(f.bbox) if f.bbox else None, method=f.method,
                                confidence=f.confidence, source_ref=f.source_ref))
    rows_by_item = {}
    for r in res.bom:
        row = m.BomItem(document_id=doc.id, item=r.item, part_number=r.part_number, description=r.description,
                        qty=r.qty, material=r.material,
                        ai_values={"part_number": r.part_number, "description": r.description, "qty": r.qty,
                                   "material": r.material, "raw": r.raw},
                        sheet_index=r.sheet, bbox=list(r.bbox), cells={k: list(v) for k, v in r.cells.items()},
                        balloon=r.balloon, method=r.method, confidence=r.confidence, source_ref=r.source_ref)
        s.add(row)
        rows_by_item[r.item] = row
    s.flush()
    for r in res.bom:  # parent links once every row has an id
        if r.parent_item and r.parent_item in rows_by_item:
            rows_by_item[r.item].parent_id = rows_by_item[r.parent_item].id
    for c in res.callouts:
        s.add(m.Callout(document_id=doc.id, kind=c.kind, text=c.text, ai_text=c.text, nominal=c.nominal,
                        tol_plus=c.tol_plus, tol_minus=c.tol_minus, prefix=c.prefix, count=c.count,
                        sheet_index=c.sheet, bbox=[float(v) for v in c.bbox],
                        anchor=[float(v) for v in c.anchor] if c.anchor else None,
                        method=c.method, confidence=float(c.confidence)))
    for rec in calls:
        s.add(m.LlmCall(document_id=doc.id, sheet_index=rec.get("sheet"), purpose=rec.get("purpose", ""),
                        provider=rec.get("provider"), model=rec.get("model"), prompt_hash=rec["prompt_hash"],
                        status=rec.get("status", ""), cached=bool(rec.get("cached")),
                        latency_ms=int(rec.get("latency_ms") or 0), bbox=rec.get("bbox"),
                        response=rec.get("response")))
    tb = res.title_block
    doc.part_number = tb["part_number"].value if tb.get("part_number") else None
    doc.revision = tb["revision"].value if tb.get("revision") else None
    doc.warnings = res.warnings


# ---------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------
def doc_result_from_db(s: Session, doc: m.Document) -> DocResult:
    """Rebuild a DocResult from the database, so engineer corrections are what
    gets compared, not the original extraction."""
    sheets = [an.read_sheet(Path(sh.data_path)) for sh in doc.sheets if sh.data_path and Path(sh.data_path).exists()]
    tb = {f.key: Field(key=f.key, value=f.value, bbox=tuple(f.bbox) if f.bbox else None, sheet=f.sheet_index or 0,
                       method=f.method, confidence=f.confidence)
          for f in s.scalars(select(m.TitleBlockField).where(m.TitleBlockField.document_id == doc.id))}
    items = list(s.scalars(select(m.BomItem).where(m.BomItem.document_id == doc.id)))
    by_id = {r.id: r for r in items}
    bom = [BomRow(item=r.item, part_number=r.part_number, description=r.description, qty=r.qty, material=r.material,
                  parent_item=by_id[r.parent_id].item if r.parent_id in by_id else None, sheet=r.sheet_index,
                  bbox=tuple(r.bbox), cells={}, method=r.method, confidence=r.confidence) for r in items]
    callouts = [Callout(kind=c.kind, text=c.text, sheet=c.sheet_index, bbox=tuple(c.bbox), nominal=c.nominal,
                        tol_plus=c.tol_plus, tol_minus=c.tol_minus, prefix=c.prefix, count=c.count,
                        anchor=tuple(c.anchor) if c.anchor else None, method=c.method, confidence=c.confidence)
                for c in s.scalars(select(m.Callout).where(m.Callout.document_id == doc.id))]
    return DocResult(sheets=sheets, title_block=tb, bom=bom, callouts=callouts)


class NotReady(RateLimited):
    """Diff waiting on its documents; reuses the parking path."""


def run_diff(s: Session, job: m.Job):
    d = s.get(m.DiffRun, job.diff_id)
    a, b = s.get(m.Document, d.doc_a_id), s.get(m.Document, d.doc_b_id)
    if any(x.status == "failed" for x in (a, b)):
        raise RuntimeError("one of the documents failed to process")
    if any(x.status not in ("done", "partial") for x in (a, b)):
        raise NotReady("documents", 5)
    d.status = "running"
    s.commit()
    for doc in (a, b):
        filestore.ensure(WORK_DIR / str(doc.id))
    result = diff_documents(doc_result_from_db(s, a), doc_result_from_db(s, b))
    d.result = result
    d.summary = result["summary"]
    d.status = "done"
    s.commit()
