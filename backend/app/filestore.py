"""Shared file storage for serverless hosting.

On a single server (docker compose) every process sees the same DATA_DIR, so
this module does nothing. On Vercel each request can land on a fresh function
instance with an empty /tmp, so with FILESTORE=db we also keep uploads, sheet
renders, extraction output and tiles in Postgres, and pull a file back into
/tmp the first time an instance needs it.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from .config import DATA_DIR
from .db import SessionLocal
from .models import StoredFile

ENABLED = os.getenv("FILESTORE", "").lower() == "db"
BATCH_BYTES = 8 << 20


def _key(path: Path) -> str:
    return path.resolve().relative_to(DATA_DIR).as_posix()


def save(path: str | Path) -> None:
    """Store a file, or every file under a directory."""
    if not ENABLED:
        return
    p = Path(path)
    files = [p] if p.is_file() else sorted(f for f in p.rglob("*") if f.is_file())
    batch, size = [], 0
    with SessionLocal() as s:
        for f in files:
            data = f.read_bytes()
            batch.append({"key": _key(f), "data": data})
            size += len(data)
            if size >= BATCH_BYTES:
                _upsert(s, batch)
                batch, size = [], 0
        if batch:
            _upsert(s, batch)
        s.commit()


def _upsert(s, rows):
    stmt = insert(StoredFile).values(rows)
    s.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"data": stmt.excluded.data}))


def ensure(path: str | Path) -> bool:
    """Make sure a file, or every stored file under a directory, is on local disk.
    Another instance may have added files since this one last looked, so for a
    directory we compare keys and fetch only what is missing here."""
    p = Path(path)
    if not ENABLED or p.is_file():
        return p.exists()
    key = _key(p)
    match = or_(StoredFile.key == key, StoredFile.key.startswith(key + "/", autoescape=True))
    with SessionLocal() as s:
        keys = s.scalars(select(StoredFile.key).where(match)).all()
        missing = [k for k in keys if not (DATA_DIR / k).is_file()]
        for i in range(0, len(missing), 200):
            for row in s.scalars(select(StoredFile).where(StoredFile.key.in_(missing[i:i + 200]))):
                _write(DATA_DIR / row.key, row.data)
    return p.exists()


def _write(dst: Path, data: bytes) -> None:
    # write then rename, so a request reading the same file never sees half of it
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f"{dst.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, dst)
