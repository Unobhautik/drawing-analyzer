"""Pieces used only by the serverless (Vercel) setup."""
import shutil

import numpy as np
import pytest


def test_nearest_without_scipy_matches_kdtree(monkeypatch):
    from app.pipeline import diff

    rng = np.random.default_rng(7)
    ref, q = rng.uniform(0, 400, (900, 4)), rng.uniform(0, 400, (300, 4))
    expected = diff._nearest(ref, q)
    monkeypatch.setattr(diff, "cKDTree", None)
    assert np.allclose(diff._nearest(ref, q), expected)


def test_filestore_round_trip(db, monkeypatch):
    from app import filestore
    from app.config import WORK_DIR

    monkeypatch.setattr(filestore, "ENABLED", True)
    d = WORK_DIR / "fs-test"
    (d / "sub").mkdir(parents=True, exist_ok=True)
    (d / "a.json").write_text("{}")
    (d / "sub" / "b.png").write_bytes(b"\x89PNG" + bytes(range(200)))
    filestore.save(d)
    shutil.rmtree(d)  # a fresh instance has nothing on disk
    assert filestore.ensure(d / "a.json")
    (d / "a.json").unlink()
    assert filestore.ensure(d)  # whole directory, including what is already gone
    assert (d / "sub" / "b.png").read_bytes()[:4] == b"\x89PNG"
    assert not filestore.ensure(WORK_DIR / "fs-test-missing.json")


@pytest.mark.parametrize("inline", [True])
def test_inline_jobs_finish_a_sample_pair(db, monkeypatch, inline):
    """No worker process: polling the diff runs the queued jobs one by one."""
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setattr(main, "INLINE_JOBS", inline)
    with TestClient(main.app) as c:
        d = c.post("/api/samples/bracket").json()
        for _ in range(10):
            r = c.get(f"/api/diffs/{d['id']}").json()
            if r["status"] in ("done", "failed"):
                break
        assert r["status"] == "done"
        assert any("qty 4 to 6" in line for line in r["summary"])
