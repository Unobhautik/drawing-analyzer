"""Open an uploaded file and turn each sheet into a `Sheet` with whatever the
file gives us for free: text spans, line work and circles for vector files,
a full resolution image for raster files.

Supported: PDF (multi page), SVG, DXF, PNG/JPG/TIFF (multi frame).
"""
from __future__ import annotations

import math
import os
from pathlib import Path

import pymupdf as fitz
import numpy as np
from PIL import Image

from .types import Sheet, Word

PT_PER_MM = 72 / 25.4
VECTOR_EXT = {".pdf", ".svg"}
RASTER_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}
DXF_EXT = {".dxf"}

# Render resolution used for OCR, crops and the viewer tiles. 200 dpi keeps
# 1.5 mm label text readable without making A0 sheets enormous.
RENDER_DPI = int(os.getenv("RENDER_DPI", "200"))

Image.MAX_IMAGE_PIXELS = 400_000_000  # big blueprints are expected


def detect_type(path: str | Path) -> str:
    ext = Path(path).suffix.lower()
    if ext in VECTOR_EXT:
        return "vector"
    if ext in DXF_EXT:
        return "dxf"
    if ext in RASTER_EXT:
        return "raster"
    raise ValueError(f"unsupported file type: {ext}")


def load_sheets(path: str | Path, work_dir: str | Path) -> list[Sheet]:
    path = Path(path)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    kind = detect_type(path)
    if kind == "vector":
        return _load_pdf_like(path, work_dir)
    if kind == "dxf":
        return _load_dxf(path, work_dir)
    return _load_raster(path, work_dir)


# ---------------------------------------------------------------------------
# PDF / SVG
# ---------------------------------------------------------------------------
def _load_pdf_like(path: Path, work_dir: Path) -> list[Sheet]:
    doc = fitz.open(path)
    sheets = []
    for i, page in enumerate(doc):
        words = _pdf_words(page)
        segments, circles = _pdf_geometry(page)
        # a page with almost no text and one big image is a scan inside a PDF
        images = page.get_images()
        is_scan = len(words) < 3 and len(images) >= 1 and len(segments) < 20
        img_path = _render_page(page, work_dir / f"sheet_{i}.png")
        scale = RENDER_DPI / 72
        sheet = Sheet(index=i, kind="raster" if is_scan else "vector", width=page.rect.width,
                      height=page.rect.height, units="pt", mm_per_unit=1 / PT_PER_MM,
                      words=words, segments=segments, circles=circles,
                      image_path=str(img_path), render_scale=scale)
        sheets.append(sheet)
    return sheets


def _render_page(page: fitz.Page, out: Path) -> Path:
    pix = page.get_pixmap(dpi=RENDER_DPI, colorspace=fitz.csGRAY, alpha=False)
    pix.save(out)
    return out


def _pdf_words(page: fitz.Page) -> list[Word]:
    out: list[Word] = []
    data = page.get_text("dict")
    for block in data.get("blocks", []):
        for line in block.get("lines", []):
            dx, dy = line.get("dir", (1.0, 0.0))
            angle = round(math.degrees(math.atan2(-dy, dx)))
            for span in line.get("spans", []):
                text = span["text"].strip()
                if not text:
                    continue
                out.append(Word(text=text, bbox=tuple(span["bbox"]), angle=angle,
                                conf=1.0, method="vector", size=span["size"]))
    return out


def _bezier(p0, p1, p2, p3, n=8):
    pts = []
    for k in range(n + 1):
        t = k / n
        a = (1 - t) ** 3
        b = 3 * (1 - t) ** 2 * t
        c = 3 * (1 - t) * t ** 2
        d = t ** 3
        pts.append((a * p0.x + b * p1.x + c * p2.x + d * p3.x, a * p0.y + b * p1.y + c * p2.y + d * p3.y))
    return pts


def _pdf_geometry(page: fitz.Page):
    segments: list[tuple] = []
    circles: list[tuple] = []
    page_area = page.rect.width * page.rect.height
    for d in page.get_drawings():
        items = d["items"]
        curves = [it for it in items if it[0] == "c"]
        r = d["rect"]
        # a closed path made only of 4 bezier curves with a square bbox is a circle
        if len(curves) == len(items) == 4 and abs(r.width - r.height) < 0.5 and r.width > 0.5:
            circles.append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2, r.width / 2))
            continue
        for it in items:
            op = it[0]
            if op == "l":
                segments.append((it[1].x, it[1].y, it[2].x, it[2].y))
            elif op == "c":
                pts = _bezier(*it[1:5])
                segments += [(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:])]
            elif op == "re":
                rr = it[1]
                if rr.width * rr.height > 0.95 * page_area:
                    continue  # page background
                segments += [(rr.x0, rr.y0, rr.x1, rr.y0), (rr.x1, rr.y0, rr.x1, rr.y1),
                             (rr.x1, rr.y1, rr.x0, rr.y1), (rr.x0, rr.y1, rr.x0, rr.y0)]
            elif op == "qu":
                q = it[1]
                pts = [q.ul, q.ur, q.lr, q.ll, q.ul]
                segments += [(a.x, a.y, b.x, b.y) for a, b in zip(pts, pts[1:])]
    return segments, circles


# ---------------------------------------------------------------------------
# DXF: read entities directly (best case, text and attributes are exact),
# and build a PDF from the same primitives so the viewer has something to show.
# ---------------------------------------------------------------------------
def _load_dxf(path: Path, work_dir: Path) -> list[Sheet]:
    import ezdxf
    from ezdxf import bbox as ezbbox

    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    units = doc.units or 4  # 4 = mm
    unit_mm = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0}.get(units, 1.0)
    ext = ezbbox.extents(msp, fast=True)
    pad = 5.0 / unit_mm
    minx, maxy = ext.extmin.x - pad, ext.extmax.y + pad
    k = unit_mm * PT_PER_MM
    width = (ext.extmax.x - ext.extmin.x + 2 * pad) * k
    height = (ext.extmax.y - ext.extmin.y + 2 * pad) * k

    def tx(x, y):
        return ((x - minx) * k, (maxy - y) * k)

    words, segments, circles = [], [], []

    def add_text(text, insert, h, rot):
        text = text.strip()
        if not text:
            return
        x, y = tx(insert[0], insert[1])
        hh = h * k
        w = len(text) * hh * 0.62
        a = math.radians(rot)
        # corners of the rotated text box, baseline at insert point
        pts = [(x, y), (x + w * math.cos(a), y - w * math.sin(a)),
               (x - hh * 1.2 * math.sin(a), y - hh * 1.2 * math.cos(a)),
               (x + w * math.cos(a) - hh * 1.2 * math.sin(a), y - w * math.sin(a) - hh * 1.2 * math.cos(a))]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        words.append(Word(text=text, bbox=(min(xs), min(ys), max(xs), max(ys)), angle=round(rot),
                          conf=1.0, method="dxf", size=hh * 1.4))

    def walk(entities):
        for e in entities:
            t = e.dxftype()
            if t == "LINE":
                (x0, y0), (x1, y1) = tx(e.dxf.start.x, e.dxf.start.y), tx(e.dxf.end.x, e.dxf.end.y)
                segments.append((x0, y0, x1, y1))
            elif t == "LWPOLYLINE":
                pts = [tx(p[0], p[1]) for p in e.get_points("xy")]
                if e.closed and pts:
                    pts.append(pts[0])
                segments.extend((a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:]))
            elif t == "CIRCLE":
                cx, cy = tx(e.dxf.center.x, e.dxf.center.y)
                circles.append((cx, cy, e.dxf.radius * k))
            elif t == "ARC":
                pts = [tx(p.x, p.y) for p in e.flattening(0.05)]
                segments.extend((a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:]))
            elif t == "TEXT":
                add_text(e.dxf.text, e.dxf.insert, e.dxf.height, e.dxf.get("rotation", 0))
            elif t == "MTEXT":
                add_text(e.plain_text(), e.dxf.insert, e.dxf.char_height, e.dxf.get("rotation", 0))
            elif t == "INSERT":
                for att in e.attribs:
                    add_text(att.dxf.text, att.dxf.insert, att.dxf.height, att.dxf.get("rotation", 0))
                walk(e.virtual_entities())

    walk(msp)

    # rebuild a viewable PDF from what we read, in the same coordinate space
    pdf = fitz.open()
    page = pdf.new_page(width=width, height=height)
    shape = page.new_shape()
    for x0, y0, x1, y1 in segments:
        shape.draw_line((x0, y0), (x1, y1))
    for cx, cy, r in circles:
        shape.draw_circle((cx, cy), r)
    shape.finish(color=(0, 0, 0), width=1.0)
    shape.commit()
    font = _font_file()
    for w in words:
        rot = int(round(w.angle / 90.0)) * 90 % 360
        x, y = (w.bbox[0], w.bbox[3]) if rot == 0 else (w.bbox[2], w.bbox[3])
        kw = {"fontfile": font, "fontname": "dejavu"} if font else {}
        page.insert_text((x, y - w.size * 0.15), w.text, fontsize=w.size / 1.4 / 0.72, rotate=rot, **kw)
    img = _render_page(page, work_dir / "sheet_0.png")
    sheet = Sheet(index=0, kind="vector", width=width, height=height, units="pt",
                  mm_per_unit=1 / PT_PER_MM, words=words, segments=segments, circles=circles,
                  image_path=str(img), render_scale=RENDER_DPI / 72,
                  meta={"dxf_units": units})
    pdf.save(work_dir / "dxf_render.pdf")
    return [sheet]


def _font_file() -> str | None:
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",):
        if os.path.exists(p):
            return p
    return None


# ---------------------------------------------------------------------------
# Raster: keep full resolution, words come later from OCR
# ---------------------------------------------------------------------------
def _flatten(im: Image.Image) -> Image.Image:
    """Put transparent pixels on white. FloorPlanCAD PNGs have a transparent
    background, which turns black on a plain grayscale convert."""
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(bg, rgba)
    return im


def _load_raster(path: Path, work_dir: Path) -> list[Sheet]:
    im = Image.open(path)
    n = getattr(im, "n_frames", 1)
    sheets = []
    for i in range(n):
        im.seek(i)
        frame = _flatten(im).convert("L")
        dpi = im.info.get("dpi", (RENDER_DPI, RENDER_DPI))[0] or RENDER_DPI
        out = work_dir / f"sheet_{i}.png"
        frame.save(out)
        w, h = frame.size
        sheets.append(Sheet(index=i, kind="raster", width=float(w), height=float(h), units="px",
                            mm_per_unit=25.4 / float(dpi), image_path=str(out), render_scale=1.0,
                            meta={"dpi": float(dpi)}))
    return sheets


def load_gray(path: str) -> np.ndarray:
    return np.array(Image.open(path).convert("L"))
