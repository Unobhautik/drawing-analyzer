"""OCR for raster sheets and for regions of vector sheets with no text layer.

Full drawings are far too big to OCR in one go: the detector downsizes the
input and 2 mm text disappears. So we cut the image into overlapping tiles,
OCR each tile at full resolution, then merge the boxes back into sheet space.
A second pass on the image rotated by 90 degrees picks up vertical text such
as rotated dimensions and sheet labels.
"""
from __future__ import annotations

import logging
from functools import lru_cache

import re

import numpy as np

from .types import Word

log = logging.getLogger(__name__)

TILE = 1280
OVERLAP = 192


@lru_cache(maxsize=1)
def _engine():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR()


def _tiles(h: int, w: int):
    step = TILE - OVERLAP
    ys = list(range(0, max(h - OVERLAP, 1), step))
    xs = list(range(0, max(w - OVERLAP, 1), step))
    for y in ys:
        for x in xs:
            yield x, y, min(x + TILE, w), min(y + TILE, h)


def _ocr_tiles(img: np.ndarray) -> list[tuple[np.ndarray, str, float]]:
    """Run OCR tile by tile. Returns (4 point box in img coords, text, score)."""
    eng = _engine()
    out = []
    h, w = img.shape[:2]
    for x0, y0, x1, y1 in _tiles(h, w):
        tile = img[y0:y1, x0:x1]
        if tile.min() > 200:  # blank paper, skip
            continue
        res, _ = eng(tile)
        for box, text, score in res or []:
            pts = np.array(box, dtype=np.float32) + np.array([x0, y0], dtype=np.float32)
            out.append((pts, text, float(score)))
    return out


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    area = lambda r: (r[2] - r[0]) * (r[3] - r[1])  # noqa: E731
    return inter / min(area(a), area(b))


def _dedupe(words: list[Word]) -> list[Word]:
    """Tiles overlap, so the same text is often read twice. Keep the longer read."""
    words = sorted(words, key=lambda w: (-len(w.text), -w.conf))
    kept: list[Word] = []
    for w in words:
        if any(_iou(w.bbox, k.bbox) > 0.6 for k in kept):
            continue
        kept.append(w)
    return kept


def clean_text(t: str) -> str:
    """Undo the usual speckle artefacts: a stray dot or colon read in place of a
    space ("ASTM.A105", "WELD :NECK"). Dots between digits and colons between
    digits (scales like 1:2) are real and kept."""
    t = re.sub(r"(?<=[A-Za-z])\.(?=[A-Za-z0-9])", " ", t)
    t = re.sub(r"(?<=[0-9])\.(?=[A-Za-z])", " ", t)
    t = re.sub(r"(?<![0-9]):|:(?![0-9])", " ", t)
    t = t.replace("'", " ").replace("`", " ")
    t = re.sub(r"(?<=[A-Za-z]{4})\.$", "", t)
    return re.sub(r"\s+", " ", t).strip()


def ocr_image(img: np.ndarray, scale: float = 1.0, offset=(0.0, 0.0), min_conf: float = 0.5,
              rotated_pass: bool = True) -> list[Word]:
    """OCR a grayscale image. `scale` is image pixels per sheet unit and
    `offset` the sheet position of the image's top left corner."""
    words: list[Word] = []
    ox, oy = offset
    for pts, text, score in _ocr_tiles(img):
        if score < min_conf or not text.strip():
            continue
        xs, ys = pts[:, 0], pts[:, 1]
        bbox = tuple(float(v) for v in (ox + xs.min() / scale, oy + ys.min() / scale, ox + xs.max() / scale, oy + ys.max() / scale))
        words.append(Word(text=clean_text(text), bbox=bbox, angle=0, conf=float(score), method="ocr",
                          size=float(ys.max() - ys.min()) / scale))

    if rotated_pass:
        # rotate 90 deg clockwise so text that reads bottom to top becomes horizontal
        rot = np.ascontiguousarray(np.rot90(img, k=-1))
        h = img.shape[0]
        for pts, text, score in _ocr_tiles(rot):
            if score < min_conf or not text.strip():
                continue
            # rotated (u, v) -> original (x, y): x = v, y = h - 1 - u
            xs = pts[:, 1]
            ys = h - 1 - pts[:, 0]
            bw, bh = xs.max() - xs.min(), ys.max() - ys.min()
            if bh < bw * 1.05:
                continue  # horizontal text already handled by the first pass
            bbox = tuple(float(v) for v in (ox + xs.min() / scale, oy + ys.min() / scale, ox + xs.max() / scale, oy + ys.max() / scale))
            words.append(Word(text=clean_text(text), bbox=bbox, angle=90, conf=float(score), method="ocr",
                              size=float(bw) / scale))
    return _dedupe(words)


def read_region(img: np.ndarray, box_px: tuple, min_conf: float = 0.3) -> tuple[str, float, tuple] | None:
    """Recognise one short line inside a box, without the detector.

    The detector tends to skip lone characters such as a revision letter or a
    quantity of "2" in a parts list cell, so for empty cells we crop the ink,
    drop speckle and run the recogniser on the crop directly. Returns
    (text, score, tight box in image pixels) or None."""
    import cv2

    x0, y0, x1, y1 = (int(round(v)) for v in box_px)
    x0, y0 = max(0, x0), max(0, y0)
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        return None
    ink = (crop < 140).astype(np.uint8)
    n, _, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    keep = [i for i in range(1, n) if st[i, 4] >= 12]
    if not keep:
        return None
    a = min(st[i, 0] for i in keep)
    b = min(st[i, 1] for i in keep)
    c = max(st[i, 0] + st[i, 2] for i in keep)
    d = max(st[i, 1] + st[i, 3] for i in keep)
    tight = crop[max(0, b - 4):d + 4, max(0, a - 4):c + 4]
    tight = cv2.copyMakeBorder(tight, 6, 6, 6, 6, cv2.BORDER_CONSTANT, value=255)
    res, _ = _engine().text_recognizer([cv2.cvtColor(tight, cv2.COLOR_GRAY2BGR)])
    if not res:
        return None
    text, score = res[0][0], float(res[0][1])
    text = clean_text(text)
    if not text or score < min_conf:
        return None
    return text, score, (x0 + a, y0 + b, x0 + c, y0 + d)
