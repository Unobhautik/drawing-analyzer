import os
from pathlib import Path

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://drawings:drawings@localhost:5432/drawings")
# hosted Postgres (Neon, Supabase, Heroku style) hands out postgres:// urls
for _prefix in ("postgres://", "postgresql://"):
    if DATABASE_URL.startswith(_prefix):
        DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len(_prefix):]
        break
DATA_DIR = Path(os.getenv("DATA_DIR", "data")).resolve()
UPLOAD_DIR = DATA_DIR / "uploads"
WORK_DIR = DATA_DIR / "work"
TILE_DIR = DATA_DIR / "tiles"
# the sample pack, used by the "try a sample pair" buttons
SAMPLES_DIR = Path(os.getenv("SAMPLES_DIR", Path(__file__).resolve().parents[2] / "samples"))
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "200"))
JOB_MAX_ATTEMPTS = int(os.getenv("JOB_MAX_ATTEMPTS", "3"))
STALE_JOB_MINUTES = int(os.getenv("STALE_JOB_MINUTES", "15"))
# no worker process (serverless hosting): run queued jobs from the polled read endpoints
WEB_URL = os.getenv("WEB_URL", "").strip()
INLINE_JOBS = os.getenv("INLINE_JOBS", "").lower() in ("1", "true", "yes")
CORS_ORIGINS = [o for o in os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",") if o]

for d in (UPLOAD_DIR, WORK_DIR, TILE_DIR):
    d.mkdir(parents=True, exist_ok=True)
