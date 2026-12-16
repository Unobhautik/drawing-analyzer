import os
import sys
import tempfile
from pathlib import Path

# Settings are read at import time, so set them before anything imports app.*
_tmp = tempfile.mkdtemp(prefix="da-test-")
os.environ.setdefault("DATA_DIR", _tmp)
os.environ["LLM_MODE"] = "off"
os.environ["LLM_CACHE_DIR"] = os.path.join(_tmp, "llm_cache")
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://drawings:drawings@localhost:5432/drawings_test")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

SAMPLES = Path(__file__).resolve().parents[2] / "samples"


@pytest.fixture(scope="session")
def samples() -> Path:
    return SAMPLES


@pytest.fixture(scope="session")
def db():
    """Fresh schema in the test database. Skips the API tests if Postgres isn't up."""
    from sqlalchemy import text

    from app.db import Base, engine
    from app import models  # noqa: F401

    try:
        with engine.connect() as c:
            c.execute(text("select 1"))
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"postgres not reachable: {e}")
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield engine
