import os
from pathlib import Path

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://drawings:drawings@localhost:5432/drawings")
DATA_DIR = Path(os.getenv("DATA_DIR", "data")).resolve()
UPLOAD_DIR = DATA_DIR / "uploads"
WORK_DIR = DATA_DIR / "work"
TILE_DIR = DATA_DIR / "tiles"
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "200"))
JOB_MAX_ATTEMPTS = int(os.getenv("JOB_MAX_ATTEMPTS", "3"))
STALE_JOB_MINUTES = int(os.getenv("STALE_JOB_MINUTES", "15"))
CORS_ORIGINS = [o for o in os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",") if o]

for d in (UPLOAD_DIR, WORK_DIR, TILE_DIR):
    d.mkdir(parents=True, exist_ok=True)
