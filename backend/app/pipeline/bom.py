"""Bill of materials parsing from a ruled parts list.

Finds the header row by keyword, maps each column to a field by the header
cell's x range, then reads the other rows. Item numbers like 2.1 or 2-1 give
the parent/child structure of an assembly.
"""
from __future__ import annotations

import re

from rapidfuzz import fuzz

from .types import BomRow, Cell, Table, union

HEADERS: dict[str, list[str]] = {
    "item": ["ITEM", "ITEM NO", "FIND NO", "POS", "NO", "BALLOON"],
    "part_number": ["PART NO", "PART NUMBER", "P/N", "PART NO.", "CODE"],
    "description": ["DESCRIPTION", "NAME", "PART NAME", "DESC"],
    "qty": ["QTY", "QUANTITY", "QTY.", "Q'TY"],
    "material": ["MATERIAL", "MATL", "SPEC", "MATERIAL/SPEC"],
}


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9/' ]", "", s.upper()).strip()


def header_key(text: str) -> str | None:
    t = _norm(text)
    if not t:
        return None
    best, score = None, 0.0
    for key, names in HEADERS.items():
        for n in names:
            sc = 100.0 if t == n else fuzz.ratio(t, n)
            if sc > score:
                best, score = key, sc
    return best if score >= 85 else None


def find_header(table: Table) -> tuple[int, dict[str, Cell]] | None:
    rows = table.rows()
    for i, row in enumerate(rows):
        cols = {}
        for cell in row:
            k = header_key(cell.text)
            if k and k not in cols:
                cols[k] = cell
        if len(cols) >= 3 and ("qty" in cols or "part_number" in cols):
            return i, cols
    return None


def _col_for(cell: Cell, cols: dict[str, Cell]) -> str | None:
    cx = (cell.bbox[0] + cell.bbox[2]) / 2
    for k, h in cols.items():
        if h.bbox[0] - 1 <= cx <= h.bbox[2] + 1:
            return k
    return None


def _qty(s: str | None) -> int | None:
    if not s:
        return None
    t = s.strip().upper()
    if len(t) <= 3:  # OCR often reads 1 as I or l and 0 as O in short cells
        t = t.replace("O", "0").replace("I", "1").replace("L", "1")
    m = re.search(r"\d+", t)
    return int(m.group()) if m else None


def _item(s: str) -> str:
    s = s.strip().replace(",", ".").replace("-", ".")
    return re.sub(r"\.+$", "", s)


def parse_bom(table: Table, sheet_index: int) -> list[BomRow]:
    hdr = find_header(table)
    if not hdr:
        return []
    hi, cols = hdr
    rows = table.rows()
    out: list[BomRow] = []
    for i, row in enumerate(rows):
        if i == hi:
            continue
        vals: dict[str, str] = {}
        boxes = {}
        words = []
        for cell in row:
            k = _col_for(cell, cols)
            if k and cell.text:
                vals[k] = cell.text
                boxes[k] = cell.bbox
                words += cell.words
        if not vals.get("item") and not vals.get("part_number"):
            continue
        item = _item(vals.get("item", str(len(out) + 1)))
        parent = item.rsplit(".", 1)[0] if "." in item else None
        conf = min((w.conf for w in words), default=0.5)
        method = words[0].method if words else "vector"
        out.append(BomRow(
            item=item, part_number=vals.get("part_number"), description=vals.get("description"),
            qty=_qty(vals.get("qty")), material=vals.get("material"), parent_item=parent,
            sheet=sheet_index, bbox=union([c.bbox for c in row]), cells=boxes, method=method,
            confidence=round(conf * 0.95, 3), raw=vals,
        ))
    out.sort(key=lambda r: [int(p) if p.isdigit() else p for p in r.item.split(".")])
    return out


def split_bom(table: Table, tol: float) -> tuple[Table | None, Table | None]:
    """A parts list usually sits right on top of the title block, so both end up
    in one group of touching cells. Keep the rows that share the header's column
    edges (going down from the header, or up if the header is at the bottom as
    in ISO 7200 style lists) and return the leftover cells as a second table."""
    hdr = find_header(table)
    if not hdr:
        return None, table
    hi, _ = hdr
    rows = table.rows()
    edges = sorted({e for c in rows[hi] for e in (c.bbox[0], c.bbox[2])})

    def aligned(row: list[Cell]) -> bool:
        if len(row) < max(3, len(rows[hi]) - 1):
            return False  # parts list rows fill (almost) every column
        return all(any(abs(c.bbox[0] - e) <= tol for e in edges) and any(abs(c.bbox[2] - e) <= tol for e in edges)
                   for c in row)

    keep = {hi}
    j = hi + 1
    while j < len(rows) and aligned(rows[j]):
        keep.add(j)
        j += 1
    if len(keep) == 1:
        j = hi - 1
        while j >= 0 and aligned(rows[j]):
            keep.add(j)
            j -= 1
    bom_cells = [c for i in keep for c in rows[i]]
    rest = [c for i, r in enumerate(rows) if i not in keep for c in r]
    bom_t = Table(bbox=union([c.bbox for c in bom_cells]), cells=bom_cells, kind="bom", row_tol=table.row_tol)
    rest_t = Table(bbox=union([c.bbox for c in rest]), cells=rest, row_tol=table.row_tol) if rest else None
    return bom_t, rest_t
