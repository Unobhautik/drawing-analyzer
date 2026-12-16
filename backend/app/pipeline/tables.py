"""Find ruled tables (title blocks, parts lists) on a sheet.

Same idea for vector and raster input: build a mask of the long horizontal and
vertical lines, then every enclosed blank region in that mask is a cell. Cells
that touch each other form a table. This copes with merged cells and with title
blocks that share their edges with the drawing frame, which trips up simple
row/column grid detection.
"""
from __future__ import annotations

import cv2
import numpy as np

from .types import Cell, Sheet, Table, Word, center, contains

WORK_PX_PER_PT = 2.0      # mask resolution for vector sheets
RASTER_WORK_MAX = 3400     # longest side of the mask for raster sheets


def _mask_from_segments(sheet: Sheet) -> tuple[np.ndarray, float]:
    s = WORK_PX_PER_PT if sheet.units == "pt" else min(1.0, RASTER_WORK_MAX / max(sheet.width, sheet.height))
    w, h = int(sheet.width * s) + 2, int(sheet.height * s) + 2
    mask = np.zeros((h, w), np.uint8)
    for x0, y0, x1, y1 in sheet.segments:
        dx, dy = abs(x1 - x0), abs(y1 - y0)
        if dx < 0.5 and dy < 0.5:
            continue
        if dy <= 0.02 * dx or dx <= 0.02 * dy:  # only axis aligned lines can bound a cell
            cv2.line(mask, (int(round(x0 * s)), int(round(y0 * s))), (int(round(x1 * s)), int(round(y1 * s))), 255, 1)
    return mask, s


def _mask_from_image(img: np.ndarray, sheet: Sheet) -> tuple[np.ndarray, float]:
    """Line mask from a raster image. `s` maps sheet units to mask pixels."""
    s = min(1.0, RASTER_WORK_MAX / max(img.shape)) * (sheet.render_scale if sheet.units == "pt" else 1.0)
    k = min(1.0, RASTER_WORK_MAX / max(img.shape))
    if k < 1.0:
        img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    bw = cv2.adaptiveThreshold(img, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15)
    length = max(25, int(min(img.shape) / 70))
    horiz = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (length, 1)))
    vert = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, length)))
    mask = cv2.bitwise_or(horiz, vert)
    # close tiny gaps at corners so cells are sealed even on a slightly skewed scan
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8), iterations=1)
    return mask, s


def raster_segments(img: np.ndarray, sheet: Sheet) -> list[tuple]:
    """Approximate line segments for a raster sheet (used for leaders and diff)."""
    mask, s = _mask_from_image(img, sheet)
    lines = cv2.HoughLinesP(mask, 1, np.pi / 180, threshold=60, minLineLength=30, maxLineGap=4)
    if lines is None:
        return []
    return [tuple(float(v) / s for v in ln) for ln in lines.reshape(-1, 4)]


def find_cells(mask: np.ndarray, s: float, sheet: Sheet) -> list[tuple]:
    inv = cv2.bitwise_not(mask)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=4)
    h, w = mask.shape
    page_area = h * w
    cells = []
    # smallest useful cell is about 6 x 3 mm
    min_w = 6 / sheet.mm_per_unit * s
    min_h = 3 / sheet.mm_per_unit * s
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if x == 0 or y == 0 or x + bw >= w or y + bh >= h:
            continue  # the paper outside every frame
        if bw < min_w or bh < min_h:
            continue
        if area > 0.08 * page_area:
            continue  # the drawing area itself
        if area < 0.80 * bw * bh:
            continue  # not rectangular, e.g. space between shapes in a view
        cells.append((x / s, y / s, (x + bw) / s, (y + bh) / s))
    return cells


def group_cells(cells: list[tuple], gap: float) -> list[list[tuple]]:
    parent = list(range(len(cells)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(cells):
        for j in range(i + 1, len(cells)):
            b = cells[j]
            if not (a[2] + gap < b[0] or b[2] + gap < a[0] or a[3] + gap < b[1] or b[3] + gap < a[1]):
                parent[find(i)] = find(j)
    groups: dict[int, list] = {}
    for i, c in enumerate(cells):
        groups.setdefault(find(i), []).append(c)
    return [g for g in groups.values() if len(g) >= 4]


def detect_tables(sheet: Sheet, img: np.ndarray | None = None) -> list[Table]:
    if sheet.kind == "vector" and sheet.segments:
        mask, s = _mask_from_segments(sheet)
    elif img is not None:
        mask, s = _mask_from_image(img, sheet)
    else:
        return []
    cells = find_cells(mask, s, sheet)
    gap = 1.5 / sheet.mm_per_unit  # cells in one table are separated by a single ruled line
    tables = []
    for group in group_cells(cells, gap):
        xs0, ys0 = min(c[0] for c in group), min(c[1] for c in group)
        xs1, ys1 = max(c[2] for c in group), max(c[3] for c in group)
        tables.append(Table(bbox=(xs0, ys0, xs1, ys1), cells=[Cell(bbox=c) for c in group],
                            row_tol=2.0 / sheet.mm_per_unit))
    return tables


def assign_words(tables: list[Table], words: list[Word]) -> None:
    """Put each word in the cell that contains its centre."""
    for t in tables:
        for cell in t.cells:
            cell.words = []
    for w in words:
        c = center(w.bbox)
        for t in tables:
            if not contains(t.bbox, c):
                continue
            hit = next((cell for cell in t.cells if contains(cell.bbox, c)), None)
            if hit is not None:
                hit.words.append(w)
                break
