import pytest

from app.pipeline.callouts import classify, fix_ocr_symbols
from app.pipeline.ocr import clean_text


@pytest.mark.parametrize("text,kind,expected", [
    ("4X Ø8.5 THRU", "hole", {"count": 4, "nominal": 8.5}),
    ("2X M6x1.0 - 6H", "thread", {"count": 2, "nominal": 6.0}),
    ("M8", "thread", {"count": None, "nominal": 8.0}),
    ("50 ±0.1", "dimension", {"nominal": 50.0, "tol_plus": 0.1, "tol_minus": 0.1}),
    ("Ø80 +0.02/-0.00", "dimension", {"nominal": 80.0, "tol_plus": 0.02, "tol_minus": 0.0, "prefix": "Ø"}),
    ("R5", "dimension", {"nominal": 5.0, "prefix": "R", "tol_plus": None}),
    ("⊕ 0.05 A B", "gdt", {"nominal": 0.05}),
    ("1. BREAK ALL SHARP EDGES", "note", {}),
])
def test_classify(text, kind, expected):
    c = classify(text)
    assert c is not None and c["kind"] == kind
    for k, v in expected.items():
        assert c[k] == v, k


def test_classify_ignores_noise():
    assert classify("abc") is None
    assert classify("   ") is None


def test_long_sentence_with_m_number_is_a_note():
    assert classify("M6 BOLT ON THE LEFT SIDE PLATE")["kind"] == "note"


@pytest.mark.parametrize("raw,clean", [
    ("ASTM.A105", "ASTM A105"),
    ("WELD :NECK", "WELD NECK"),
    ("BODY.", "BODY"),
    ("12:1", "12:1"),
])
def test_clean_text(raw, clean):
    assert clean_text(raw) == clean


def test_ocr_reads_diameter_as_zero():
    assert fix_ocr_symbols("080") == "Ø80"
    assert fix_ocr_symbols("O25 H7") == "Ø25 H7"
    assert fix_ocr_symbols("0.5") == "0.5"
