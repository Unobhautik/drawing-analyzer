"""Plain data types shared by the extraction and diff code.

Coordinates are always in the sheet's canonical space: origin top left, y down.
For PDF, SVG and DXF that is PDF points (1/72 in). For raster sheets it is
full resolution pixels. `Sheet.mm_per_unit` converts back to millimetres.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

BBox = tuple[float, float, float, float]


def union(boxes: list[BBox]) -> BBox:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def center(b: BBox) -> tuple[float, float]:
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


def contains(outer: BBox, pt: tuple[float, float], pad: float = 0.0) -> bool:
    return outer[0] - pad <= pt[0] <= outer[2] + pad and outer[1] - pad <= pt[1] <= outer[3] + pad


def overlap(a: BBox, b: BBox, pad: float = 0.0) -> bool:
    return not (a[2] + pad < b[0] or b[2] + pad < a[0] or a[3] + pad < b[1] or b[3] + pad < a[1])


@dataclass
class Word:
    text: str
    bbox: BBox
    angle: float = 0.0          # degrees, 90 = reads bottom to top
    conf: float = 1.0
    method: str = "vector"      # vector | dxf | ocr | llm
    size: float = 0.0           # text height in sheet units

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Cell:
    bbox: BBox
    words: list[Word] = field(default_factory=list)

    @property
    def text(self) -> str:
        ws = sorted(self.words, key=lambda w: (round(w.bbox[1] / max(w.size, 4)), w.bbox[0]))
        return " ".join(w.text.strip() for w in ws if w.text.strip())


@dataclass
class Table:
    bbox: BBox
    cells: list[Cell]
    kind: str = "unknown"       # title_block | bom | unknown
    row_tol: float = 2.0        # sheet units; cells whose top edges are this close share a row

    def rows(self, tol: float | None = None) -> list[list[Cell]]:
        """Group cells into rows by their top edge, each row sorted left to right."""
        tol = self.row_tol if tol is None else tol
        rows: list[list[Cell]] = []
        for c in sorted(self.cells, key=lambda c: (c.bbox[1], c.bbox[0])):
            if rows and abs(rows[-1][0].bbox[1] - c.bbox[1]) <= tol:
                rows[-1].append(c)
            else:
                rows.append([c])
        return [sorted(r, key=lambda c: c.bbox[0]) for r in rows]


@dataclass
class Sheet:
    index: int
    kind: str                   # vector | raster
    width: float
    height: float
    units: str                  # pt | px
    mm_per_unit: float
    words: list[Word] = field(default_factory=list)
    segments: list[BBox] = field(default_factory=list)          # x0, y0, x1, y1
    circles: list[tuple[float, float, float]] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    image_path: str | None = None    # full resolution render used for OCR, crops and raster diff
    render_scale: float = 1.0        # image pixels per sheet unit
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Field:
    key: str
    value: str | None
    bbox: BBox | None
    sheet: int
    method: str
    confidence: float
    source_ref: str | None = None


@dataclass
class BomRow:
    item: str
    part_number: str | None
    description: str | None
    qty: int | None
    material: str | None
    parent_item: str | None
    sheet: int
    bbox: BBox
    cells: dict[str, BBox]
    method: str
    confidence: float
    raw: dict[str, str] = field(default_factory=dict)
    balloon: dict | None = None
    source_ref: str | None = None


@dataclass
class Callout:
    kind: str                   # dimension | hole | thread | gdt | note | balloon
    text: str
    sheet: int
    bbox: BBox
    nominal: float | None = None
    tol_plus: float | None = None
    tol_minus: float | None = None
    prefix: str | None = None   # Ø, R, M
    count: int | None = None
    anchor: tuple[float, float] | None = None
    method: str = "vector"
    confidence: float = 1.0


@dataclass
class DocResult:
    sheets: list[Sheet]
    title_block: dict[str, Field]
    bom: list[BomRow]
    callouts: list[Callout]
    llm_calls: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
