"""Title block parsing.

A title block is a table where most cells hold a small label (PART NO, REV,
SCALE...) and a value. We match labels against a synonym list, take the rest
of the cell as the value, and fall back to the neighbouring cell when a cell
only has the label.
"""
from __future__ import annotations

import re

from rapidfuzz import fuzz

from .types import Cell, Field, Table, Word, union

LABELS: dict[str, list[str]] = {
    "part_number": ["PART NO", "PART NUMBER", "PART NO.", "P/N", "PN", "DWG NO", "DRAWING NO", "DRAWING NUMBER", "DOC NO"],
    "revision": ["REV", "REVISION", "REV."],
    "material": ["MATERIAL", "MATL", "MAT'L", "MAT"],
    "scale": ["SCALE"],
    "units": ["UNITS", "UNIT", "DIMENSIONS IN"],
    "drawn_by": ["DRAWN BY", "DRAWN", "DRN", "AUTHOR", "DESIGNED BY", "DRAFTER"],
    "date": ["DATE", "DRAWN DATE", "ISSUE DATE"],
    "title": ["TITLE", "DRAWING TITLE", "PART NAME"],
    "sheet": ["SHEET", "SHT"],
    "finish": ["FINISH", "SURFACE FINISH"],
    "checked": ["CHECKED", "CHECKED BY", "CHK"],
    "company": ["COMPANY", "CUSTOMER"],
}
REQUIRED = ["part_number", "revision"]
CORE_KEYS = ["title", "part_number", "revision", "material", "scale", "units", "drawn_by", "date"]


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9/' ]", "", s.upper()).strip()


def match_label(text: str) -> tuple[str | None, float]:
    t = _norm(text)
    best, score = None, 0.0
    for key, names in LABELS.items():
        for n in names:
            sc = 100.0 if t == n else fuzz.ratio(t, n)
            if sc > score:
                best, score = key, sc
    return (best, score) if score >= 88 else (None, score)


def _split_cell(cell: Cell) -> tuple[str | None, list[Word], list[Word]]:
    """Return (label key, label words, value words) for one cell."""
    words = sorted(cell.words, key=lambda w: (w.bbox[1], w.bbox[0]))
    if not words:
        return None, [], []
    # "LABEL: value" written in one string
    first = words[0]
    if ":" in first.text:
        head, _, tail = first.text.partition(":")
        key, _ = match_label(head)
        if key:
            rest = [Word(text=tail.strip(), bbox=first.bbox, angle=first.angle, conf=first.conf,
                         method=first.method, size=first.size)] if tail.strip() else []
            return key, [first], rest + words[1:]
    # label is the smallest text near the top; try 1 to 3 leading words
    for n in (3, 2, 1):
        if len(words) < n:
            continue
        head = " ".join(w.text for w in words[:n])
        key, _ = match_label(head)
        if key:
            return key, words[:n], words[n:]
    return None, [], words


def parse_title_block(table: Table, sheet_index: int) -> dict[str, Field]:
    rows = table.rows()
    found: dict[str, Field] = {}
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            key, label_words, value_words = _split_cell(cell)
            if not key or key in found:
                continue
            target_words = value_words
            target_cell = cell
            if not target_words and c + 1 < len(row):
                # label only: value sits in the next cell to the right
                nk, _, nv = _split_cell(row[c + 1])
                if nk is None and nv:
                    target_words, target_cell = nv, row[c + 1]
            value = " ".join(w.text for w in sorted(target_words, key=lambda w: (round(w.bbox[1]), w.bbox[0])))
            value = value.strip() or None
            if target_words:
                bbox = union([w.bbox for w in target_words])
                conf = min(w.conf for w in target_words)
                method = target_words[0].method
            else:
                bbox, conf, method = target_cell.bbox, 0.3, label_words[0].method if label_words else "vector"
            found[key] = Field(key=key, value=_clean(key, value), bbox=bbox, sheet=sheet_index,
                               method=method, confidence=round(conf * (0.95 if method != "llm" else 0.7), 3))
    return found


def _clean(key: str, value: str | None) -> str | None:
    if value is None:
        return None
    v = value.strip()
    if key in ("revision", "units", "part_number"):
        v = v.replace(" ", "") if key == "revision" else v
        v = v.upper()
    if key == "scale":
        v = v.replace(" ", "").replace(";", ":")
    return v


def score_title_block(table: Table) -> int:
    keys = set()
    for cell in table.cells:
        k, _, _ = _split_cell(cell)
        if k:
            keys.add(k)
    return len(keys)
