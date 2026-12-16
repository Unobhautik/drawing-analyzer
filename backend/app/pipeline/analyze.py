"""Runs the extraction steps for a drawing.

The steps are separate functions so the job runner can checkpoint between
them. `analyze_file` chains them in one go, which is what the tests and the
CLI use.

    load_sheets -> prepare_sheet (OCR if needed, tables) -> extract_sheet
                -> refine_with_llm (only for low confidence regions) -> finalize
"""
from __future__ import annotations

import io
import json
import logging
from dataclasses import asdict
from pathlib import Path

import numpy as np
from PIL import Image

from . import bom as bom_mod
from . import callouts as callout_mod
from . import titleblock as tb_mod
from .llm import BOM_PROMPT, TITLE_BLOCK_PROMPT, Gateway
from .loaders import load_gray, load_sheets
from .ocr import ocr_image, read_region
from .tables import assign_words, detect_tables, raster_segments
from .types import BomRow, Callout, Cell, DocResult, Field, Sheet, Table, Word, center, contains

log = logging.getLogger(__name__)

MIN_TB_KEYS = 3


# ---------------------------------------------------------------------------
# step 2: OCR (raster only) + table detection
# ---------------------------------------------------------------------------
def prepare_sheet(sheet: Sheet) -> Sheet:
    img = None
    if sheet.kind == "raster" or len(sheet.words) < 3:
        img = load_gray(sheet.image_path)
        scale = sheet.render_scale
        sheet.words = ocr_image(img, scale=scale)
        if sheet.kind == "raster":
            sheet.segments = raster_segments(img, sheet)
    sheet.tables = detect_tables(sheet, img if sheet.kind == "raster" else None)
    assign_words(sheet.tables, sheet.words)
    tol = 1.5 / sheet.mm_per_unit
    tables = []
    for t in sheet.tables:
        bom_t, rest = bom_mod.split_bom(t, tol)
        if bom_t is not None:
            tables.append(bom_t)
        if rest is not None:
            if tb_mod.score_title_block(rest) >= MIN_TB_KEYS:
                rest.kind = "title_block"
            tables.append(rest)
    sheet.tables = tables
    if img is not None:
        fill_empty_cells(sheet, img)
    return sheet


def fill_empty_cells(sheet: Sheet, img: np.ndarray) -> None:
    """Second look at title block and parts list cells that came back empty."""
    s = sheet.render_scale
    pad = 0.6 / sheet.mm_per_unit
    for t in sheet.tables:
        if t.kind not in ("title_block", "bom"):
            continue
        for cell in t.cells:
            x0, y0, x1, y1 = cell.bbox
            if t.kind == "title_block":
                key, label, value = tb_mod._split_cell(cell)
                if not key or value:
                    continue
                y0 = max(w.bbox[3] for w in label)  # value sits under the label
            elif cell.words:
                continue
            hit = read_region(img, ((x0 + pad) * s, (y0 + pad) * s, (x1 - pad) * s, (y1 - pad) * s))
            if hit:
                text, score, (a, b, c, d) = hit
                cell.words.append(Word(text=text, bbox=(a / s, b / s, c / s, d / s), conf=score,
                                       method="ocr", size=(d - b) / s))


# ---------------------------------------------------------------------------
# step 3: rule based extraction on one sheet
# ---------------------------------------------------------------------------
def extract_sheet(sheet: Sheet) -> tuple[dict[str, Field], list[BomRow]]:
    tb: dict[str, Field] = {}
    rows: list[BomRow] = []
    for t in sheet.tables:
        if t.kind == "title_block":
            fields = tb_mod.parse_title_block(t, sheet.index)
            if len(fields) > len(tb):
                tb = fields
        elif t.kind == "bom":
            rows += bom_mod.parse_bom(t, sheet.index)
    return tb, rows


def loose_words(sheet: Sheet) -> list[Word]:
    """Words outside the title block and BOM, i.e. callout candidates."""
    known = [t for t in sheet.tables if t.kind in ("title_block", "bom")]
    return [w for w in sheet.words if not any(contains(t.bbox, center(w.bbox)) for t in known)]


# ---------------------------------------------------------------------------
# step 4: ask a vision model, but only about small crops we are unsure of
# ---------------------------------------------------------------------------
def crop_png(sheet: Sheet, bbox, pad_mm: float = 3.0) -> bytes:
    img = Image.open(sheet.image_path)
    s = sheet.render_scale
    pad = pad_mm / sheet.mm_per_unit
    x0, y0 = max(0, int((bbox[0] - pad) * s)), max(0, int((bbox[1] - pad) * s))
    x1, y1 = min(img.width, int((bbox[2] + pad) * s)), min(img.height, int((bbox[3] + pad) * s))
    buf = io.BytesIO()
    img.crop((x0, y0, x1, y1)).save(buf, format="PNG")
    return buf.getvalue()


def refine_with_llm(sheet: Sheet, tb: dict[str, Field], rows: list[BomRow], gw: Gateway | None,
                    calls: list[dict]) -> tuple[dict[str, Field], list[BomRow]]:
    if gw is None or not gw.enabled:
        return tb, rows

    tb_table = next((t for t in sheet.tables if t.kind == "title_block"), None)
    missing = [k for k in tb_mod.REQUIRED if not (tb.get(k) and tb[k].value)]
    region = None
    if tb_table is not None and missing:
        region = tb_table.bbox
    elif tb_table is None and sheet.index == 0 and (sheet.kind == "raster" or len(sheet.words) < 20):
        # no ruled title block found: look at the usual corner
        region = (sheet.width * 0.55, sheet.height * 0.65, sheet.width, sheet.height)
    if region is not None:
        data, rec = gw.ask_json(TITLE_BLOCK_PROMPT, crop_png(sheet, region))
        rec.update(sheet=sheet.index, purpose="title_block", bbox=list(region))
        calls.append(rec)
        if data:
            for k in tb_mod.CORE_KEYS:
                if data.get(k) and not (tb.get(k) and tb[k].value):
                    tb[k] = Field(key=k, value=str(data[k]).strip(), bbox=tuple(region), sheet=sheet.index,
                                  method="llm", confidence=0.7, source_ref=f"llm:{rec['prompt_hash']}")

    bom_table = next((t for t in sheet.tables if t.kind == "bom"), None)
    if bom_table is not None and any(r.qty is None or not r.part_number for r in rows if r.sheet == sheet.index):
        data, rec = gw.ask_json(BOM_PROMPT, crop_png(sheet, bom_table.bbox))
        rec.update(sheet=sheet.index, purpose="bom", bbox=list(bom_table.bbox))
        calls.append(rec)
        if data and isinstance(data.get("rows"), list):
            by_item = {str(r.get("item", "")).strip(): r for r in data["rows"]}
            for r in rows:
                fix = by_item.get(r.item)
                if not fix:
                    continue
                if r.qty is None and fix.get("qty") is not None:
                    try:
                        r.qty = int(fix["qty"])
                        r.method, r.confidence = "llm", 0.7
                        r.source_ref = f"llm:{rec['prompt_hash']}"
                    except (TypeError, ValueError):
                        pass
                if not r.part_number and fix.get("part_number"):
                    r.part_number = str(fix["part_number"])
                    r.method, r.confidence = "llm", 0.7
                    r.source_ref = f"llm:{rec['prompt_hash']}"
    return tb, rows


# ---------------------------------------------------------------------------
# step 5: document level merge
# ---------------------------------------------------------------------------
def finalize(sheets: list[Sheet], per_sheet: list[tuple[dict[str, Field], list[BomRow]]]) -> DocResult:
    title_block: dict[str, Field] = {}
    for tb, _ in per_sheet:  # first sheet wins per field, later sheets fill gaps
        for k, f in tb.items():
            if k not in title_block or (not title_block[k].value and f.value):
                title_block[k] = f
    bom: list[BomRow] = []
    seen = set()
    for _, rows in per_sheet:
        for r in rows:
            key = (r.item, r.part_number)
            if key in seen:  # BOM repeated on several sheets
                continue
            seen.add(key)
            bom.append(r)
    items = {r.item for r in bom}
    callouts: list[Callout] = []
    for sh in sheets:
        callouts += callout_mod.extract_callouts(sh, loose_words(sh), items)
    for c in callouts:
        if c.kind == "balloon":
            for r in bom:
                if r.item == c.text and r.balloon is None:
                    r.balloon = {"sheet": c.sheet, "bbox": list(c.bbox)}
    warnings = []
    for k in tb_mod.REQUIRED:
        if not (title_block.get(k) and title_block[k].value):
            warnings.append(f"title block field '{k}' not found")
    if not bom:
        warnings.append("no parts list found")
    return DocResult(sheets=sheets, title_block=title_block, bom=bom, callouts=callouts, warnings=warnings)


def analyze_file(path: str | Path, work_dir: str | Path, gateway: Gateway | None = None) -> DocResult:
    sheets = load_sheets(path, work_dir)
    per_sheet = []
    calls: list[dict] = []
    for sh in sheets:
        prepare_sheet(sh)
        tb, rows = extract_sheet(sh)
        tb, rows = refine_with_llm(sh, tb, rows, gateway, calls)
        per_sheet.append((tb, rows))
    res = finalize(sheets, per_sheet)
    res.llm_calls = calls
    return res


# ---------------------------------------------------------------------------
# (de)serialisation for checkpoints
# ---------------------------------------------------------------------------
def sheet_to_dict(sh: Sheet) -> dict:
    d = asdict(sh)
    return d


def sheet_from_dict(d: dict) -> Sheet:
    tables = []
    for t in d.get("tables", []):
        cells = [Cell(bbox=tuple(c["bbox"]), words=[Word(**{**w, "bbox": tuple(w["bbox"])}) for w in c["words"]])
                 for c in t["cells"]]
        tables.append(Table(bbox=tuple(t["bbox"]), cells=cells, kind=t["kind"], row_tol=t.get("row_tol", 2.0)))
    words = [Word(**{**w, "bbox": tuple(w["bbox"])}) for w in d.get("words", [])]
    return Sheet(index=d["index"], kind=d["kind"], width=d["width"], height=d["height"], units=d["units"],
                 mm_per_unit=d["mm_per_unit"], words=words, segments=[tuple(s) for s in d.get("segments", [])],
                 circles=[tuple(c) for c in d.get("circles", [])], tables=tables, image_path=d.get("image_path"),
                 render_scale=d.get("render_scale", 1.0), meta=d.get("meta", {}))


def save_sheet(sh: Sheet, path: Path):
    path.write_text(json.dumps(sheet_to_dict(sh), default=to_jsonable))


def read_sheet(path: Path) -> Sheet:
    return sheet_from_dict(json.loads(path.read_text()))


def to_jsonable(obj):
    if isinstance(obj, np.generic):
        return obj.item()
    return obj
