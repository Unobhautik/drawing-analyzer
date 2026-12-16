"""End to end through the HTTP API and the job queue, against a real Postgres."""
import pytest
from fastapi.testclient import TestClient

from app import jobs
from app import models as m
from app.db import SessionLocal
from app.pipeline.llm import Gateway, RateLimited


@pytest.fixture(scope="module")
def client(db):
    from app.main import app

    with TestClient(app) as c:
        yield c


def drain(gateway=None):
    """Run queued jobs inline, the same way the worker loop does."""
    gw = gateway or Gateway([], mode="off")
    ran = 0
    while True:
        with SessionLocal() as s:
            job = jobs.claim(s)
            if job is None:
                return ran
            jobs.run_job(s, job, gw)
            ran += 1


def upload(client, path):
    with open(path, "rb") as f:
        r = client.post("/api/documents", files={"file": (path.name, f)})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture(scope="module")
def bracket(client, samples):
    a = upload(client, samples / "bracket/BR-1042_revA.pdf")
    b = upload(client, samples / "bracket/BR-1042_revB.pdf")
    assert a["status"] == "queued"
    assert drain() == 2
    return a["id"], b["id"]


def test_rejects_unknown_file_type(client):
    r = client.post("/api/documents", files={"file": ("notes.txt", b"hello")})
    assert r.status_code == 400


def test_document_is_extracted_with_locations(client, bracket):
    d = client.get(f"/api/documents/{bracket[0]}").json()
    assert d["status"] == "done"
    assert d["part_number"] == "BR-1042" and d["revision"] == "A"
    tb = {f["key"]: f for f in d["title_block"]}
    assert tb["material"]["value"] == "AL 6061-T6"
    # every extracted value points back at a box on a sheet
    for f in d["title_block"] + d["bom"] + d["callouts"]:
        assert f["bbox"] and len(f["bbox"]) == 4
    assert d["sheets"][0]["dzi_url"].endswith(".dzi")
    dzi = client.get(d["sheets"][0]["dzi_url"])
    assert dzi.status_code == 200 and b"<Image" in dzi.content


def test_bom_search(client, bracket):
    r = client.get("/api/bom", params={"part_number": "ISO4017"}).json()
    assert r["total"] == 2  # rev A and rev B
    assert {i["document"]["revision"] for i in r["items"]} == {"A", "B"}
    r = client.get("/api/bom", params={"material": "ss 304", "revision": "B"}).json()
    assert r["total"] >= 1 and all("304" in i["material"] for i in r["items"])
    r = client.get("/api/bom", params={"q": "washer", "document_id": bracket[0]}).json()
    assert r["total"] == 1


def test_correction_keeps_ai_value_and_writes_audit(client, bracket):
    d = client.get(f"/api/documents/{bracket[0]}").json()
    row = next(r for r in d["bom"] if r["part_number"] == "ISO7089-6")
    r = client.patch(f"/api/bom/{row['id']}", json={"qty": 5, "reason": "counted on the model", "user": "bhautik"})
    assert r.status_code == 200
    out = r.json()
    assert out["qty"] == 5 and out["corrected"] and out["ai_values"]["qty"] == 4
    audit = client.get(f"/api/documents/{bracket[0]}/audit").json()
    assert audit[0]["field"] == "qty" and audit[0]["old_value"] == "4" and audit[0]["new_value"] == "5"
    assert audit[0]["user"] == "bhautik"

    field = next(f for f in d["title_block"] if f["key"] == "drawn_by")
    r = client.patch(f"/api/title-block/{field['id']}", json={"value": "B. Prajapati", "user": "bhautik"}).json()
    assert r["value"] == "B. Prajapati" and r["ai_value"] != r["value"] and r["corrected"]

    # put the qty back so the diff test sees the drawing as drawn
    client.patch(f"/api/bom/{row['id']}", json={"qty": 4, "user": "bhautik"})


def test_diff_through_the_queue(client, bracket):
    r = client.post("/api/diffs", json={"doc_a": bracket[0], "doc_b": bracket[1]})
    assert r.status_code == 201
    drain()
    d = client.get(f"/api/diffs/{r.json()['id']}").json()
    assert d["status"] == "done"
    text = " ".join(d["summary"])
    assert "Material changed from AL 6061-T6 to SS 304" in text
    assert "qty 4 to 6" in text
    assert d["result"]["geometry"], "expected geometry regions"
    assert all("bbox_a" in g or "bbox_b" in g for g in d["result"]["geometry"])


def test_rate_limited_job_is_parked_not_failed(client, samples, monkeypatch):
    doc = upload(client, samples / "gearbox/GB-3000_revA.pdf")

    def boom(*a, **k):
        raise RateLimited("gemini", 42)

    monkeypatch.setattr(jobs, "run_analyze", boom)
    with SessionLocal() as s:
        job = jobs.claim(s)
        jobs.run_job(s, job, Gateway([], mode="off"))
        s.refresh(job)
        assert job.status == "parked"
        assert job.attempts == 0
        assert "rate limited" in job.last_error
        # not claimable until run_after
        assert jobs.claim(s) is None
        job.run_after = jobs.utcnow()
        s.commit()
    monkeypatch.undo()
    drain()
    assert client.get(f"/api/documents/{doc['id']}").json()["status"] == "done"


def test_failing_job_retries_then_fails(client, samples, monkeypatch):
    doc = upload(client, samples / "gearbox/GB-3000_revB.pdf")

    def broken(*a, **k):
        raise RuntimeError("bad file")

    monkeypatch.setattr(jobs, "run_analyze", broken)
    for _ in range(3):
        with SessionLocal() as s:
            job = jobs.claim(s)
            assert job is not None
            jobs.run_job(s, job, Gateway([], mode="off"))
            job.run_after = jobs.utcnow()  # skip the backoff wait
            s.commit()
    with SessionLocal() as s:
        job = s.query(m.Job).filter_by(document_id=doc["id"]).one()
        assert job.status == "failed" and job.attempts == 3
    assert client.get(f"/api/documents/{doc['id']}").json()["status"] == "failed"

    # retry from the API runs it again for real
    monkeypatch.undo()
    assert client.post(f"/api/jobs/{job.id}/retry").status_code == 200
    drain()
    assert client.get(f"/api/documents/{doc['id']}").json()["status"] == "done"
