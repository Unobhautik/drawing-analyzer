"""Database tables.

Extracted values keep the model's answer (`ai_value` / `ai_values`) next to the
current value, so a correction never loses what the pipeline originally said.
Every edit also writes an AuditLog row.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text,
                        UniqueConstraint)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

Json = JSON().with_variant(JSONB(), "postgresql")


def now():
    return datetime.now(timezone.utc)


class Document(Base):
    __tablename__ = "document"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    filename: Mapped[str] = mapped_column(String(300))
    file_path: Mapped[str] = mapped_column(String(500))
    file_type: Mapped[str] = mapped_column(String(20))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued processing done partial failed
    part_number: Mapped[str | None] = mapped_column(String(120), index=True)
    revision: Mapped[str | None] = mapped_column(String(20))
    warnings: Mapped[list] = mapped_column(Json, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    sheets: Mapped[list[Sheet]] = relationship(back_populates="document", order_by="Sheet.index",
                                               cascade="all, delete-orphan")


class Sheet(Base):
    __tablename__ = "sheet"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), index=True)
    index: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(10))
    width: Mapped[float] = mapped_column(Float)
    height: Mapped[float] = mapped_column(Float)
    units: Mapped[str] = mapped_column(String(4))
    mm_per_unit: Mapped[float] = mapped_column(Float)
    render_scale: Mapped[float] = mapped_column(Float)
    image_width: Mapped[int] = mapped_column(Integer, default=0)
    image_height: Mapped[int] = mapped_column(Integer, default=0)
    image_path: Mapped[str | None] = mapped_column(String(500))
    dzi_path: Mapped[str | None] = mapped_column(String(500))
    data_path: Mapped[str | None] = mapped_column(String(500))  # full sheet JSON (words, tables, geometry)

    document: Mapped[Document] = relationship(back_populates="sheets")


class Job(Base):
    __tablename__ = "job"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # analyze | diff
    document_id: Mapped[int | None] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), index=True)
    diff_id: Mapped[int | None] = mapped_column(ForeignKey("diff_run.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)  # queued running parked done failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    locked_by: Mapped[str | None] = mapped_column(String(80))
    last_error: Mapped[str | None] = mapped_column(Text)
    progress: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class JobStep(Base):
    __tablename__ = "job_step"
    __table_args__ = (UniqueConstraint("job_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("job.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    output: Mapped[dict] = mapped_column(Json, default=dict)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class TitleBlockField(Base):
    __tablename__ = "title_block_field"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(40))
    value: Mapped[str | None] = mapped_column(Text)
    ai_value: Mapped[str | None] = mapped_column(Text)
    sheet_index: Mapped[int | None] = mapped_column(Integer)
    bbox: Mapped[list | None] = mapped_column(Json)
    method: Mapped[str] = mapped_column(String(20))
    confidence: Mapped[float] = mapped_column(Float)
    source_ref: Mapped[str | None] = mapped_column(String(120))
    corrected: Mapped[bool] = mapped_column(Boolean, default=False)


class BomItem(Base):
    __tablename__ = "bom_item"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("bom_item.id", ondelete="SET NULL"))
    item: Mapped[str] = mapped_column(String(20))
    part_number: Mapped[str | None] = mapped_column(String(120), index=True)
    description: Mapped[str | None] = mapped_column(Text)
    qty: Mapped[int | None] = mapped_column(Integer)
    material: Mapped[str | None] = mapped_column(String(200), index=True)
    ai_values: Mapped[dict] = mapped_column(Json, default=dict)
    sheet_index: Mapped[int] = mapped_column(Integer)
    bbox: Mapped[list] = mapped_column(Json)
    cells: Mapped[dict] = mapped_column(Json, default=dict)
    balloon: Mapped[dict | None] = mapped_column(Json)
    method: Mapped[str] = mapped_column(String(20))
    confidence: Mapped[float] = mapped_column(Float)
    source_ref: Mapped[str | None] = mapped_column(String(120))
    corrected: Mapped[bool] = mapped_column(Boolean, default=False)


class Callout(Base):
    __tablename__ = "callout"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    text: Mapped[str] = mapped_column(Text)
    ai_text: Mapped[str] = mapped_column(Text)
    nominal: Mapped[float | None] = mapped_column(Float)
    tol_plus: Mapped[float | None] = mapped_column(Float)
    tol_minus: Mapped[float | None] = mapped_column(Float)
    prefix: Mapped[str | None] = mapped_column(String(8))
    count: Mapped[int | None] = mapped_column(Integer)
    sheet_index: Mapped[int] = mapped_column(Integer)
    bbox: Mapped[list] = mapped_column(Json)
    anchor: Mapped[list | None] = mapped_column(Json)
    method: Mapped[str] = mapped_column(String(20))
    confidence: Mapped[float] = mapped_column(Float)
    corrected: Mapped[bool] = mapped_column(Boolean, default=False)


class DiffRun(Base):
    __tablename__ = "diff_run"
    id: Mapped[int] = mapped_column(primary_key=True)
    doc_a_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"))
    doc_b_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    result: Mapped[dict | None] = mapped_column(Json)
    summary: Mapped[list | None] = mapped_column(Json)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), index=True)
    entity: Mapped[str] = mapped_column(String(30))
    entity_id: Mapped[int] = mapped_column(Integer)
    field: Mapped[str] = mapped_column(String(40))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    user: Mapped[str] = mapped_column(String(120), default="anonymous")
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LlmCall(Base):
    __tablename__ = "llm_call"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int | None] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), index=True)
    sheet_index: Mapped[int | None] = mapped_column(Integer)
    purpose: Mapped[str] = mapped_column(String(40))
    provider: Mapped[str | None] = mapped_column(String(40))
    model: Mapped[str | None] = mapped_column(String(80))
    prompt_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20))
    cached: Mapped[bool] = mapped_column(Boolean, default=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    bbox: Mapped[list | None] = mapped_column(Json)
    response: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class StoredFile(Base):
    """Copy of a file under DATA_DIR, keyed by its path relative to DATA_DIR.
    Only used when FILESTORE=db (serverless hosting, see app/filestore.py)."""
    __tablename__ = "stored_file"
    key: Mapped[str] = mapped_column(String(500), primary_key=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)
