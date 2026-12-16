"""
Builds the sample test pack used by the accuracy tests.

The drawings are generated from small specs below, so the ground truth is
exact: every title block value, BOM row and callout we expect the pipeline to
find is written to <name>.truth.json next to the drawing, and the changes
between Rev A and Rev B go into expected_changes.json.

Outputs (in samples/):
  bracket/      Rev A + Rev B as vector PDF and DXF
  flange/       Rev A + Rev B as 2 sheet vector PDF and as a "scanned" multipage TIFF
  gearbox/      Rev A + Rev B assembly PDF with a nested BOM and balloons
  floorplan/    Rev A + Rev B floor plan as SVG and PNG

Run:  python scripts/make_samples.py
"""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path

import ezdxf
import fitz  # PyMuPDF
import numpy as np
from PIL import Image
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "samples"

SHEET_W, SHEET_H = 420.0, 297.0  # A3 landscape, millimetres

FONT_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/Library/Fonts/DejaVuSans.ttf",
]


def _register_font() -> str:
    for p in FONT_PATHS:
        if os.path.exists(p):
            pdfmetrics.registerFont(TTFont("DejaVu", p))
            return "DejaVu"
    # Helvetica can't draw Ø or GD&T symbols, but the rest still works
    return "Helvetica"


FONT = _register_font()


# ---------------------------------------------------------------------------
# A tiny drawing model. Coordinates are millimetres, origin top left, y down,
# so they match how PDF viewers (and PyMuPDF) report positions.
# ---------------------------------------------------------------------------
class Sheet:
    def __init__(self):
        self.ops: list[tuple] = []

    def line(self, x0, y0, x1, y1):
        self.ops.append(("line", x0, y0, x1, y1))

    def rect(self, x, y, w, h):
        self.line(x, y, x + w, y)
        self.line(x + w, y, x + w, y + h)
        self.line(x + w, y + h, x, y + h)
        self.line(x, y + h, x, y)

    def circle(self, cx, cy, r):
        self.ops.append(("circle", cx, cy, r))

    def arc(self, cx, cy, r, start, end):
        # angles in degrees, counter clockwise on screen (y down flips it later)
        self.ops.append(("arc", cx, cy, r, start, end))

    def text(self, x, y, s, size=3.0, angle=0):
        """x, y is the left end of the baseline. size is cap height in mm."""
        self.ops.append(("text", x, y, s, size, angle))


def write_pdf(sheets: list[Sheet], path: Path):
    c = canvas.Canvas(str(path), pagesize=(SHEET_W * mm, SHEET_H * mm))
    for sh in sheets:
        c.setLineWidth(0.35 * mm)
        for op in sh.ops:
            kind = op[0]
            if kind == "line":
                _, x0, y0, x1, y1 = op
                c.line(x0 * mm, (SHEET_H - y0) * mm, x1 * mm, (SHEET_H - y1) * mm)
            elif kind == "circle":
                _, cx, cy, r = op
                c.circle(cx * mm, (SHEET_H - cy) * mm, r * mm)
            elif kind == "arc":
                _, cx, cy, r, a0, a1 = op
                c.arc((cx - r) * mm, (SHEET_H - cy - r) * mm, (cx + r) * mm,
                      (SHEET_H - cy + r) * mm, startAng=a0, extent=a1 - a0)
            elif kind == "text":
                _, x, y, s, size, angle = op
                c.saveState()
                c.translate(x * mm, (SHEET_H - y) * mm)
                c.rotate(angle)
                c.setFont(FONT, size * mm / 0.72)
                c.drawString(0, 0, s)
                c.restoreState()
        c.showPage()
    c.save()


def write_dxf(sheet: Sheet, path: Path):
    doc = ezdxf.new("R2018", setup=True)
    doc.units = ezdxf.units.MM
    msp = doc.modelspace()
    for op in sheet.ops:
        kind = op[0]
        if kind == "line":
            _, x0, y0, x1, y1 = op
            msp.add_line((x0, SHEET_H - y0), (x1, SHEET_H - y1))
        elif kind == "circle":
            _, cx, cy, r = op
            msp.add_circle((cx, SHEET_H - cy), r)
        elif kind == "arc":
            _, cx, cy, r, a0, a1 = op
            msp.add_arc((cx, SHEET_H - cy), r, a0, a1)
        elif kind == "text":
            _, x, y, s, size, angle = op
            msp.add_text(s, height=size, rotation=angle).set_placement((x, SHEET_H - y))
    doc.saveas(path)


def write_svg(sheet: Sheet, path: Path, labels: list[tuple] | None = None):
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{SHEET_W}mm" height="{SHEET_H}mm" '
        f'viewBox="0 0 {SHEET_W} {SHEET_H}">',
        f'<rect x="0" y="0" width="{SHEET_W}" height="{SHEET_H}" fill="white"/>',
        '<g stroke="black" stroke-width="0.35" fill="none">',
    ]
    for op in sheet.ops:
        kind = op[0]
        if kind == "line":
            _, x0, y0, x1, y1 = op
            out.append(f'<line x1="{x0:.2f}" y1="{y0:.2f}" x2="{x1:.2f}" y2="{y1:.2f}"/>')
        elif kind == "circle":
            _, cx, cy, r = op
            out.append(f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}"/>')
        elif kind == "arc":
            _, cx, cy, r, a0, a1 = op
            p0 = (cx + r * math.cos(math.radians(a0)), cy - r * math.sin(math.radians(a0)))
            p1 = (cx + r * math.cos(math.radians(a1)), cy - r * math.sin(math.radians(a1)))
            large = 1 if (a1 - a0) % 360 > 180 else 0
            out.append(f'<path d="M {p0[0]:.2f} {p0[1]:.2f} A {r} {r} 0 {large} 0 {p1[0]:.2f} {p1[1]:.2f}"/>')
    out.append("</g>")
    for op in sheet.ops:
        if op[0] == "text":
            _, x, y, s, size, angle = op
            out.append(
                f'<text x="{x:.2f}" y="{y:.2f}" font-size="{size / 0.72:.2f}" font-family="DejaVu Sans" '
                f'transform="rotate({-angle} {x:.2f} {y:.2f})">{_xml(s)}</text>'
            )
    out.append("</svg>")
    path.write_text("\n".join(out))


def _xml(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def scan_like(pdf_path: Path, out_path: Path, dpi=200, seed=1):
    """Render a PDF and make it look scanned: small skew, blur and noise."""
    import cv2

    rng = np.random.default_rng(seed)
    pages = []
    doc = fitz.open(pdf_path)
    for i, page in enumerate(doc):
        pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w).copy()
        h, w = img.shape
        angle = 0.35 if i % 2 == 0 else -0.3
        m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
        img = cv2.warpAffine(img, m, (w, h), borderValue=255)
        img = cv2.GaussianBlur(img, (3, 3), 0.6)
        # sparse speckle instead of gaussian noise, keeps the files small
        speck = rng.random(img.shape)
        img[speck < 0.002] = 90
        img[(speck > 0.002) & (speck < 0.003) & (img < 128)] = 230
        img = np.where(img > 200, 255, img).astype(np.uint8)
        pages.append(Image.fromarray(img))
    if out_path.suffix.lower() in (".tif", ".tiff"):
        pages[0].save(out_path, save_all=True, append_images=pages[1:], compression="tiff_deflate",
                      dpi=(dpi, dpi))
    else:
        pages[0].save(out_path, dpi=(dpi, dpi))


# ---------------------------------------------------------------------------
# Shared drawing furniture: frame, title block, BOM table, notes
# ---------------------------------------------------------------------------
TB_X, TB_Y, TB_W = 230.0, 247.0, 180.0
TB_ROW_H = 10.0

# (label, key, width) per row
TB_LAYOUT = [
    [("TITLE", "title", 120), ("COMPANY", "company", 60)],
    [("PART NO", "part_number", 70), ("REV", "revision", 25), ("SCALE", "scale", 35), ("SHEET", "sheet", 50)],
    [("MATERIAL", "material", 95), ("UNITS", "units", 35), ("FINISH", "finish", 50)],
    [("DRAWN BY", "drawn_by", 70), ("DATE", "date", 55), ("CHECKED", "checked", 55)],
]


def draw_frame(sh: Sheet):
    sh.rect(5, 5, SHEET_W - 10, SHEET_H - 10)
    sh.rect(10, 10, SHEET_W - 20, SHEET_H - 20)


def draw_title_block(sh: Sheet, tb: dict, sheet_no: str):
    vals = dict(tb, sheet=sheet_no)
    y = TB_Y
    sh.line(TB_X, TB_Y, TB_X + TB_W, TB_Y)
    sh.line(TB_X, TB_Y, TB_X, TB_Y + TB_ROW_H * len(TB_LAYOUT))
    for row in TB_LAYOUT:
        x = TB_X
        for label, key, w in row:
            sh.text(x + 1.2, y + 2.6, label, size=1.6)
            sh.text(x + 2.0, y + 8.0, str(vals.get(key, "")), size=3.0)
            x += w
            if x < TB_X + TB_W - 0.1:
                sh.line(x, y, x, y + TB_ROW_H)
        y += TB_ROW_H
        if y < TB_Y + TB_ROW_H * len(TB_LAYOUT) - 0.1:
            sh.line(TB_X, y, TB_X + TB_W, y)
    # the last row closes against the inner frame line at y=287


BOM_COLS = [("ITEM", "item", 15), ("PART NO", "part_number", 40), ("DESCRIPTION", "description", 65),
            ("QTY", "qty", 15), ("MATERIAL", "material", 45)]
BOM_ROW_H = 7.0


def draw_bom(sh: Sheet, rows: list[dict], bottom: float = TB_Y, x0: float = TB_X):
    n = len(rows) + 1
    top = bottom - BOM_ROW_H * n
    width = sum(c[2] for c in BOM_COLS)
    for i in range(n + 1):
        sh.line(x0, top + i * BOM_ROW_H, x0 + width, top + i * BOM_ROW_H)
    x = x0
    for _, _, w in BOM_COLS:
        sh.line(x, top, x, bottom)
        x += w
    sh.line(x, top, x, bottom)

    def put_row(r, values, size):
        x = x0
        for (label, key, w), v in zip(BOM_COLS, values):
            sh.text(x + 1.5, top + r * BOM_ROW_H + 4.8, str(v), size=size)
            x += w

    put_row(0, [c[0] for c in BOM_COLS], 2.2)
    for i, row in enumerate(rows, start=1):
        put_row(i, [row.get(k, "") for _, k, _ in BOM_COLS], 2.4)
    return top


def draw_notes(sh: Sheet, notes: list[str], x=20.0, y=225.0):
    sh.text(x, y, "NOTES:", size=2.8)
    for i, n in enumerate(notes, start=1):
        sh.text(x, y + 5.0 * i, f"{i}. {n}", size=2.4)


def hdim(sh: Sheet, x0, x1, y, text, ext_from=None):
    """Horizontal dimension line with arrows-as-ticks and text above the middle."""
    sh.line(x0, y, x1, y)
    for x in (x0, x1):
        sh.line(x, y - 2, x, y + 2)
        if ext_from is not None:
            sh.line(x, ext_from + 1.5, x, y + 2)
    tw = len(text) * 1.9
    sh.text((x0 + x1) / 2 - tw / 2, y - 1.5, text, size=2.8)


def vdim(sh: Sheet, y0, y1, x, text, ext_from=None):
    """Vertical dimension, text rotated 90 degrees (reads bottom to top)."""
    sh.line(x, y0, x, y1)
    for y in (y0, y1):
        sh.line(x - 2, y, x + 2, y)
        if ext_from is not None:
            sh.line(ext_from - 1.5, y, x - 2, y)
    tw = len(text) * 1.9
    sh.text(x - 1.5, (y0 + y1) / 2 + tw / 2, text, size=2.8, angle=90)


def leader(sh: Sheet, tx, ty, px, py, text):
    """Leader from a callout text to a point on the geometry."""
    sh.text(tx, ty, text, size=2.8)
    sh.line(tx - 1, ty - 1, px, py)


def gdt_frame(sh: Sheet, x, y, cells: list[str]):
    widths = [7 if len(c) <= 1 else 4 + len(c) * 2.0 for c in cells]
    h = 6
    total = sum(widths)
    sh.rect(x, y, total, h)
    cx = x
    for c, w in zip(cells, widths):
        if cx > x:
            sh.line(cx, y, cx, y + h)
        sh.text(cx + 1.5, y + 4.3, c, size=2.8)
        cx += w
    return total


def balloon(sh: Sheet, cx, cy, label, px, py):
    sh.circle(cx, cy, 4.0)
    tw = len(label) * 1.9
    sh.text(cx - tw / 2, cy + 1.4, label, size=2.8)
    d = math.hypot(px - cx, py - cy)
    sh.line(cx + (px - cx) * 4 / d, cy + (py - cy) * 4 / d, px, py)


# ---------------------------------------------------------------------------
# Part specs. Rev B is always Rev A plus a few known edits.
# ---------------------------------------------------------------------------
def bracket_spec(rev: str) -> dict:
    tb = {
        "title": "BRACKET, MOUNTING", "company": "NORTHWIND MFG", "part_number": "BR-1042",
        "revision": "A", "scale": "1:1", "material": "AL 6061-T6", "units": "MM",
        "finish": "ANODIZE CLEAR", "drawn_by": "R. MEHTA", "date": "2026-11-02", "checked": "S. IYER",
    }
    bom = [
        {"item": "1", "part_number": "BR-1042-01", "description": "PLATE, BRACKET", "qty": 1, "material": "AL 6061-T6"},
        {"item": "2", "part_number": "ISO4017-M6x20", "description": "HEX BOLT M6x20", "qty": 4, "material": "STEEL 8.8"},
        {"item": "3", "part_number": "ISO7089-6", "description": "WASHER M6", "qty": 4, "material": "STEEL"},
        {"item": "4", "part_number": "ISO4032-M6", "description": "HEX NUT M6", "qty": 4, "material": "STEEL 8"},
    ]
    spec = {"tb": tb, "bom": bom, "holes": 4, "center_x": 100.0, "height_tol": "±0.1",
            "notes": ["BREAK ALL SHARP EDGES 0.5 MAX.", "GENERAL TOLERANCE ±0.2 UNLESS NOTED.",
                      "ANODIZE CLEAR PER MIL-A-8625."]}
    if rev == "B":
        spec = copy.deepcopy(spec)
        spec["tb"].update(revision="B", material="SS 304", finish="PASSIVATE", date="2026-12-01")
        spec["bom"][0]["material"] = "SS 304"
        spec["bom"][1]["qty"] = 6
        spec["bom"][2]["qty"] = 6
        spec["holes"] = 6
        spec["center_x"] = 110.0
        spec["height_tol"] = "±0.05"
        spec["notes"][2] = "PASSIVATE PER ASTM A967."
    return spec


def bracket_sheet(spec: dict) -> tuple[Sheet, list[dict]]:
    sh = Sheet()
    draw_frame(sh)
    # front view: 120 x 80 plate
    px, py, pw, ph = 40.0, 60.0, 120.0, 80.0
    sh.rect(px, py, pw, ph)
    holes = [(px + 10, py + 10), (px + pw - 10, py + 10), (px + 10, py + ph - 10), (px + pw - 10, py + ph - 10)]
    if spec["holes"] == 6:
        holes += [(px + pw / 2 - 30, py + 10), (px + pw / 2 - 30, py + ph - 10)]
    for hx, hy in holes:
        sh.circle(hx, hy, 3.25)
    cx, cy = spec["center_x"], py + ph / 2
    sh.circle(cx, cy, 10)
    sh.line(cx - 14, cy, cx + 14, cy)
    sh.line(cx, cy - 14, cx, cy + 14)
    # side view
    sh.rect(185, py, 6, ph)
    hdim(sh, 185, 191, py - 8, "6", ext_from=py)

    hole_txt = f"{spec['holes']}X Ø6.5 THRU"
    callouts = [
        {"text": "120", "kind": "dimension", "nominal": 120.0},
        {"text": f"80 {spec['height_tol']}", "kind": "dimension", "nominal": 80.0,
         "tol_plus": float(spec["height_tol"][1:]), "tol_minus": float(spec["height_tol"][1:])},
        {"text": hole_txt, "kind": "hole", "nominal": 6.5, "count": spec["holes"]},
        {"text": "Ø20 +0.02/-0.01", "kind": "dimension", "nominal": 20.0, "tol_plus": 0.02, "tol_minus": 0.01},
        {"text": "6", "kind": "dimension", "nominal": 6.0},
        {"text": "⊕ Ø0.1 A B", "kind": "gdt", "nominal": 0.1},
    ]
    hdim(sh, px, px + pw, py + ph + 15, "120", ext_from=py + ph)
    vdim(sh, py, py + ph, px - 15, callouts[1]["text"], ext_from=px)
    leader(sh, 45, 48, holes[0][0] - 2, holes[0][1] - 2, hole_txt)
    leader(sh, cx + 18, cy - 18, cx + 7, cy - 7, "Ø20 +0.02/-0.01")
    gdt_frame(sh, cx + 16, cy + 14, ["⊕", "Ø0.1", "A", "B"])
    sh.line(cx + 16, cy + 17, cx + 9, cy + 6)

    draw_notes(sh, spec["notes"])
    draw_bom(sh, spec["bom"])
    draw_title_block(sh, spec["tb"], "1 OF 1")
    return sh, callouts


def flange_spec(rev: str) -> dict:
    tb = {
        "title": "FLANGE, WELD NECK 4 IN", "company": "NORTHWIND MFG", "part_number": "FL-2210",
        "revision": "A", "scale": "1:2", "material": "ASTM A105", "units": "MM",
        "finish": "AS FORGED", "drawn_by": "K. SHAH", "date": "2026-10-14", "checked": "S. IYER",
    }
    bom = [
        {"item": "1", "part_number": "FL-2210-01", "description": "FLANGE BODY", "qty": 1, "material": "ASTM A105"},
        {"item": "2", "part_number": "GK-4IN-150", "description": "GASKET, SPIRAL WOUND", "qty": 1, "material": "SS316/GRAPHITE"},
        {"item": "3", "part_number": "ST-M16x90", "description": "STUD BOLT M16x90", "qty": 6, "material": "ASTM A193 B7"},
        {"item": "4", "part_number": "NT-M16", "description": "HEX NUT M16", "qty": 12, "material": "ASTM A194 2H"},
    ]
    spec = {"tb": tb, "bom": bom, "holes": 6, "bore_tol": "+0.03/-0.00",
            "notes": ["FACE FINISH 3.2 Ra.", "HOLES EQUALLY SPACED ON PCD.", "MARK PART NO AND HEAT NO."]}
    if rev == "B":
        spec = copy.deepcopy(spec)
        spec["tb"].update(revision="B", material="ASTM A350 LF2", date="2026-12-03")
        spec["bom"][0]["material"] = "ASTM A350 LF2"
        del spec["bom"][1]  # gasket now supplied separately
        for r, item in zip(spec["bom"], ["1", "2", "3"]):
            r["item"] = item
        spec["bom"][1]["qty"] = 8
        spec["bom"][2]["qty"] = 16
        spec["bom"].append({"item": "4", "part_number": "WS-M16", "description": "SPRING WASHER M16",
                            "qty": 16, "material": "SPRING STEEL"})
        spec["holes"] = 8
        spec["bore_tol"] = "+0.02/-0.00"
    return spec


def flange_sheets(spec: dict) -> tuple[list[Sheet], list[dict]]:
    s1 = Sheet()
    draw_frame(s1)
    cx, cy = 110.0, 130.0
    s1.circle(cx, cy, 55)
    s1.circle(cx, cy, 42)  # PCD
    s1.circle(cx, cy, 20)
    n = spec["holes"]
    for i in range(n):
        a = 2 * math.pi * i / n + math.pi / 2
        s1.circle(cx + 42 * math.cos(a), cy - 42 * math.sin(a), 4.5)
    s1.line(cx - 62, cy, cx + 62, cy)
    s1.line(cx, cy - 62, cx, cy + 62)
    hole_txt = f"{n}X Ø18 THRU"
    leader(s1, cx + 45, cy - 58, cx + 42 * math.cos(math.pi / 2 - 0.9) + 2, cy - 42 * math.sin(math.pi / 2 - 0.9), hole_txt)
    leader(s1, cx - 85, cy - 40, cx - 14, cy - 14, f"Ø80 {spec['bore_tol']}")
    s1.text(cx - 20, cy + 70, "Ø220", size=2.8)
    s1.text(cx + 30, cy + 70, "Ø168 PCD", size=2.8)
    # section view
    sx = 200.0
    s1.rect(sx, cy - 55, 24, 110)
    s1.rect(sx + 24, cy - 25, 40, 50)
    hdim(s1, sx, sx + 24, cy + 68, "24", ext_from=cy + 55)
    vdim(s1, cy - 25, cy + 25, sx + 74, "50", ext_from=sx + 64)
    gdt_frame(s1, sx + 10, cy - 75, ["▱", "0.05"])
    draw_title_block(s1, spec["tb"], "1 OF 2")

    s2 = Sheet()
    draw_frame(s2)
    draw_notes(s2, spec["notes"], x=20, y=40)
    draw_bom(s2, spec["bom"])
    draw_title_block(s2, spec["tb"], "2 OF 2")

    bt = spec["bore_tol"]
    callouts = [
        {"text": hole_txt, "kind": "hole", "nominal": 18.0, "count": n},
        {"text": f"Ø80 {bt}", "kind": "dimension", "nominal": 80.0,
         "tol_plus": float(bt.split("/")[0]), "tol_minus": abs(float(bt.split("/")[1]))},
        {"text": "Ø220", "kind": "dimension", "nominal": 220.0},
        {"text": "Ø168 PCD", "kind": "dimension", "nominal": 168.0},
        {"text": "24", "kind": "dimension", "nominal": 24.0},
        {"text": "50", "kind": "dimension", "nominal": 50.0},
        {"text": "▱ 0.05", "kind": "gdt", "nominal": 0.05},
    ]
    return [s1, s2], callouts


def gearbox_spec(rev: str) -> dict:
    tb = {
        "title": "GEARBOX ASSEMBLY 1:15", "company": "NORTHWIND MFG", "part_number": "GB-3000",
        "revision": "A", "scale": "1:2", "material": "SEE BOM", "units": "MM",
        "finish": "PAINT RAL 5015", "drawn_by": "A. DESAI", "date": "2026-09-30", "checked": "R. MEHTA",
    }
    bom = [
        {"item": "1", "part_number": "GB-3001", "description": "HOUSING", "qty": 1, "material": "EN-GJL-250"},
        {"item": "2", "part_number": "GB-3100", "description": "INPUT SHAFT ASSY", "qty": 1, "material": "-"},
        {"item": "2.1", "part_number": "GB-3101", "description": "INPUT SHAFT", "qty": 1, "material": "42CrMo4"},
        {"item": "2.2", "part_number": "6204-2RS", "description": "BEARING", "qty": 2, "material": "STEEL"},
        {"item": "2.3", "part_number": "DIN471-20", "description": "CIRCLIP", "qty": 1, "material": "SPRING STEEL"},
        {"item": "3", "part_number": "GB-3200", "description": "OUTPUT SHAFT ASSY", "qty": 1, "material": "-"},
        {"item": "3.1", "part_number": "GB-3201", "description": "OUTPUT SHAFT", "qty": 1, "material": "42CrMo4"},
        {"item": "3.2", "part_number": "6206-2RS", "description": "BEARING", "qty": 2, "material": "STEEL"},
        {"item": "4", "part_number": "GB-3002", "description": "COVER", "qty": 1, "material": "EN-GJL-250"},
        {"item": "5", "part_number": "ISO4762-M8x25", "description": "SOCKET HEAD SCREW", "qty": 8, "material": "STEEL 8.8"},
    ]
    spec = {"tb": tb, "bom": bom, "gasket": False,
            "notes": ["FILL WITH 0.8 L ISO VG 220 OIL.", "TORQUE ITEM 5 TO 25 Nm."]}
    if rev == "B":
        spec = copy.deepcopy(spec)
        spec["tb"].update(revision="B", date="2026-12-05")
        spec["bom"][3]["part_number"] = "6205-2RS"
        spec["bom"][9]["qty"] = 10
        spec["bom"].append({"item": "6", "part_number": "GB-3003", "description": "GASKET, COVER", "qty": 1, "material": "NBR"})
        spec["gasket"] = True
        spec["notes"][1] = "TORQUE ITEM 5 TO 28 Nm."
    return spec


def gearbox_sheet(spec: dict) -> tuple[Sheet, list[dict], dict]:
    sh = Sheet()
    draw_frame(sh)
    # simple section of the assembly
    sh.rect(40, 50, 130, 110)        # housing
    sh.rect(170, 70, 12, 70)         # cover
    sh.rect(20, 80, 60, 12)          # input shaft
    sh.rect(120, 115, 80, 16)        # output shaft
    sh.rect(52, 74, 10, 24)          # bearing 2.2
    sh.rect(140, 108, 12, 30)        # bearing 3.2
    if spec["gasket"]:
        sh.rect(167, 70, 3, 70)      # gasket between housing and cover
    balloons = {
        "1": (60, 35, 60, 50), "2": (25, 65, 30, 80), "2.2": (57, 115, 57, 98), "3": (205, 105, 195, 115),
        "3.2": (146, 155, 146, 138), "4": (195, 60, 182, 72), "5": (160, 175, 165, 160),
    }
    if spec["gasket"]:
        balloons["6"] = (180, 160, 168, 140)
    for label, (bx, by, tx, ty) in balloons.items():
        balloon(sh, bx, by, label, tx, ty)
    hdim(sh, 40, 170, 185, "130", ext_from=160)
    vdim(sh, 50, 160, 30, "110", ext_from=40)
    draw_notes(sh, spec["notes"], x=20, y=230)
    draw_bom(sh, spec["bom"])
    draw_title_block(sh, spec["tb"], "1 OF 1")
    callouts = [
        {"text": "130", "kind": "dimension", "nominal": 130.0},
        {"text": "110", "kind": "dimension", "nominal": 110.0},
    ]
    return sh, callouts, {k: v[:2] for k, v in balloons.items()}


# ---------------------------------------------------------------------------
# Floor plan (FloorPlanCAD style: walls, doors, windows, furniture, no title block)
# ---------------------------------------------------------------------------
def floorplan_sheet(rev: str) -> tuple[Sheet, list[dict]]:
    sh = Sheet()
    objs = []

    def wall(x0, y0, x1, y1, t=2.0):
        if y0 == y1:
            sh.rect(min(x0, x1), y0 - t / 2, abs(x1 - x0), t)
        else:
            sh.rect(x0 - t / 2, min(y0, y1), t, abs(y1 - y0))

    def door(x, y, w, label):
        sh.line(x, y, x, y - w)
        sh.arc(x, y, w, 0, 90)
        objs.append({"label": label, "bbox": [x - 1, y - w - 1, x + w + 1, y + 1]})

    def window(x0, x1, y):
        for dy in (-1, 0, 1):
            sh.line(x0, y + dy, x1, y + dy)
        objs.append({"label": "window", "bbox": [x0, y - 1.5, x1, y + 1.5]})

    def box(x, y, w, h, label):
        sh.rect(x, y, w, h)
        sh.line(x, y, x + w, y + h)
        objs.append({"label": label, "bbox": [x, y, x + w, y + h]})

    # outer walls and two internal walls
    wall(40, 40, 380, 40)
    wall(40, 260, 380, 260)
    wall(40, 40, 40, 260)
    wall(380, 40, 380, 260)
    wall(200, 40, 200, 180)
    wall(200, 180, 380, 180)
    window(80, 140, 40)
    window(260, 330, 40)
    door(200, 230, 25, "single_door")
    if rev == "A":
        door(250, 180, 25, "single_door")
    box(70, 80, 60, 35, "bed")
    tx = 270 if rev == "A" else 300
    box(tx, 90, 40, 25, "table")
    box(80, 200, 50, 20, "sofa")
    if rev == "B":
        box(330, 200, 40, 15, "wardrobe")
    return sh, objs


# ---------------------------------------------------------------------------
def tb_truth(tb: dict) -> dict:
    return {k: tb[k] for k in ("title", "part_number", "revision", "material", "scale", "units", "drawn_by", "date")}


def bom_truth(bom: list[dict]) -> list[dict]:
    out = []
    for r in bom:
        parent = r["item"].rsplit(".", 1)[0] if "." in r["item"] else None
        out.append({**r, "qty": int(r["qty"]), "parent_item": parent})
    return out


def dump(path: Path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def main():
    OUT.mkdir(exist_ok=True)

    # bracket: PDF + DXF
    d = OUT / "bracket"
    d.mkdir(exist_ok=True)
    for rev in "AB":
        spec = bracket_spec(rev)
        sh, callouts = bracket_sheet(spec)
        write_pdf([sh], d / f"BR-1042_rev{rev}.pdf")
        write_dxf(sh, d / f"BR-1042_rev{rev}.dxf")
        dump(d / f"BR-1042_rev{rev}.truth.json", {
            "sheets": 1, "title_block": tb_truth(spec["tb"]), "bom": bom_truth(spec["bom"]), "callouts": callouts,
        })

    # flange: 2 sheet PDF + scanned TIFF
    d = OUT / "flange"
    d.mkdir(exist_ok=True)
    for rev in "AB":
        spec = flange_spec(rev)
        sheets, callouts = flange_sheets(spec)
        write_pdf(sheets, d / f"FL-2210_rev{rev}.pdf")
        scan_like(d / f"FL-2210_rev{rev}.pdf", d / f"FL-2210_rev{rev}_scan.tif", seed=ord(rev))
        dump(d / f"FL-2210_rev{rev}.truth.json", {
            "sheets": 2, "title_block": tb_truth(spec["tb"]), "bom": bom_truth(spec["bom"]), "callouts": callouts,
        })

    # gearbox: PDF with nested BOM and balloons
    d = OUT / "gearbox"
    d.mkdir(exist_ok=True)
    for rev in "AB":
        spec = gearbox_spec(rev)
        sh, callouts, balloons = gearbox_sheet(spec)
        write_pdf([sh], d / f"GB-3000_rev{rev}.pdf")
        dump(d / f"GB-3000_rev{rev}.truth.json", {
            "sheets": 1, "title_block": tb_truth(spec["tb"]), "bom": bom_truth(spec["bom"]),
            "callouts": callouts, "balloons": balloons,
        })

    # floor plan: SVG + PNG
    d = OUT / "floorplan"
    d.mkdir(exist_ok=True)
    for rev in "AB":
        sh, objs = floorplan_sheet(rev)
        write_svg(sh, d / f"plan01_rev{rev}.svg")
        write_pdf([sh], d / f"_tmp_{rev}.pdf")
        scan_like(d / f"_tmp_{rev}.pdf", d / f"plan01_rev{rev}.png", dpi=100, seed=7)
        (d / f"_tmp_{rev}.pdf").unlink()
        dump(d / f"plan01_rev{rev}.truth.json", {"sheets": 1, "objects": objs})

    # expected changes for each Rev A -> Rev B pair (geometry boxes in mm, top left origin)
    pairs = {
        "bracket": {
            "title_block": {"revision": ["A", "B"], "material": ["AL 6061-T6", "SS 304"], "date": ["2026-11-02", "2026-12-01"]},
            "bom_changed": [
                {"part_number": "BR-1042-01", "field": "material", "before": "AL 6061-T6", "after": "SS 304"},
                {"part_number": "ISO4017-M6x20", "field": "qty", "before": 4, "after": 6},
                {"part_number": "ISO7089-6", "field": "qty", "before": 4, "after": 6},
            ],
            "bom_added": [], "bom_removed": [],
            "callouts_changed": [["80 ±0.1", "80 ±0.05"], ["4X Ø6.5 THRU", "6X Ø6.5 THRU"]],
            "geometry": [
                {"change": "added", "bbox": [66, 66, 74, 74]},
                {"change": "added", "bbox": [66, 126, 74, 134]},
                {"change": "moved", "bbox": [86, 86, 124, 114]},
            ],
        },
        "flange": {
            "title_block": {"revision": ["A", "B"], "material": ["ASTM A105", "ASTM A350 LF2"], "date": ["2026-10-14", "2026-12-03"]},
            "bom_changed": [
                {"part_number": "FL-2210-01", "field": "material", "before": "ASTM A105", "after": "ASTM A350 LF2"},
                {"part_number": "ST-M16x90", "field": "qty", "before": 6, "after": 8},
                {"part_number": "NT-M16", "field": "qty", "before": 12, "after": 16},
            ],
            "bom_added": ["WS-M16"], "bom_removed": ["GK-4IN-150"],
            "callouts_changed": [["6X Ø18 THRU", "8X Ø18 THRU"], ["Ø80 +0.03/-0.00", "Ø80 +0.02/-0.00"]],
            "geometry": [{"change": "added", "bbox": [60, 80, 160, 180]}],
        },
        "gearbox": {
            "title_block": {"revision": ["A", "B"], "date": ["2026-09-30", "2026-12-05"]},
            "bom_changed": [
                {"item": "2.2", "field": "part_number", "before": "6204-2RS", "after": "6205-2RS"},
                {"part_number": "ISO4762-M8x25", "field": "qty", "before": 8, "after": 10},
            ],
            "bom_added": ["GB-3003"], "bom_removed": [],
            "callouts_changed": [],
            "geometry": [{"change": "added", "bbox": [165, 68, 186, 166]}],
        },
        "floorplan": {
            "geometry": [
                {"change": "removed", "bbox": [249, 154, 276, 181], "label": "single_door"},
                {"change": "moved", "bbox": [270, 90, 340, 115], "label": "table"},
                {"change": "added", "bbox": [330, 200, 370, 215], "label": "wardrobe"},
            ],
        },
    }
    dump(OUT / "expected_changes.json", pairs)
    print("samples written to", OUT)


if __name__ == "__main__":
    main()
