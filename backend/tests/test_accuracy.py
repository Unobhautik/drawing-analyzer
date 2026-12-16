"""Extraction and diff accuracy against the hand written truth files in samples/.

Runs with the LLM switched off, so these numbers are what the deterministic
pipeline gets on its own. Thresholds sit a little under the current scores so
a regression fails CI but small OCR wobble across library versions doesn't.
"""
from collections import defaultdict

import pytest

from app.eval.score import run_all, run_diffs
from app.pipeline.titleblock import CORE_KEYS


@pytest.fixture(scope="module")
def extraction():
    return run_all()


@pytest.fixture(scope="module")
def diffs():
    return run_diffs()


def test_title_block_accuracy_per_field(extraction):
    hits, totals = defaultdict(int), defaultdict(int)
    for _, s in extraction:
        for k, ok in s["title_block"].items():
            totals[k] += 1
            hits[k] += ok
    report = {k: hits[k] / totals[k] for k in CORE_KEYS if totals[k]}
    print("\ntitle block accuracy:", {k: round(v, 2) for k, v in report.items()})
    # every core field is checked separately, none may drop below 90%
    assert set(report) >= {"part_number", "revision", "material", "scale", "units", "drawn_by", "date"}
    for k, acc in report.items():
        assert acc >= 0.9, f"{k}: {acc:.2f}"


def test_parts_list(extraction):
    cells = []
    for name, s in extraction:
        b = s["bom"]
        assert b["rows_found"] == b["rows_expected"], name
        assert b["extra_rows"] == 0, name
        cells.append(b["cell_accuracy"])
        assert b["cell_accuracy"] >= 0.9, name
    assert sum(cells) / len(cells) >= 0.97


def test_callout_recall(extraction):
    recalls = [s["callouts"]["recall"] for _, s in extraction]
    for (name, s), r in zip(extraction, recalls):
        assert r >= 0.8, f"{name} missed {s['callouts']['missed']}"
    assert sum(recalls) / len(recalls) >= 0.95


def test_revision_diff(diffs):
    for name, s, _ in diffs:
        print(f"\n{name}: {s}")
        if s["meta_recall"] is not None:
            assert s["meta_recall"] >= 0.85, f"{name} missed {s['missed']}"
        if s["geometry_recall"] is not None:
            assert s["geometry_recall"] >= 0.9, f"{name} missed {s['missed']}"
            assert s["geometry_type_match"] >= 0.8, name


def test_diff_summary_is_plain_english(diffs):
    by_name = {n.split(" vs ")[0]: d for n, _, d in diffs}
    text = " ".join(by_name["bracket/BR-1042_revA.pdf"]["summary"])
    assert "Revision A to B" in text
    assert "qty" in text
    assert "Material changed" in text or "material" in text.lower()
