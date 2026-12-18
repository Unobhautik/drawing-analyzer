"""Make a Rev B of a real FloorPlanCAD sheet so the raster diff has a public drawing to work on.

FloorPlanCAD only ships single sheets, not revisions, so Rev B is edited by hand
here, the way the assignment suggests:

  * the dining table and its six chairs are taken out          -> removed
  * the armchair by the window is shifted 60 px to the left   -> moved
  * a small cabinet (box with a cross) is drawn by the wall     -> added

Usage: python scripts/make_floorplancad_revb.py samples/floorplancad
Writes <dir>/fpc_0001-0023_revB.png next to the Rev A file and prints the
changed boxes in pixels and in mm (200 dpi, the loader default for PNGs).
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

CLEAR = (0, 0, 0, 0)  # the source PNGs have a transparent background
INK = (20, 20, 20, 255)
MM_PER_PX = 25.4 / 200

DINING = (296, 795, 478, 948)      # table plus chairs
ARMCHAIR = (392, 382, 480, 474)    # top armchair
ARMCHAIR_SHIFT = (-60, 0)
CABINET = (445, 525, 505, 575)


def furniture_mask(px: np.ndarray) -> np.ndarray:
    """Dark grey strokes only, so the coloured grid and wall lines crossing a box stay put."""
    rgb = px[..., :3].astype(int)
    spread = rgb.max(axis=-1) - rgb.min(axis=-1)
    return (spread < 30) & (rgb.mean(axis=-1) < 200) & (px[..., 3] > 0)


def erase(arr: np.ndarray, box) -> None:
    x0, y0, x1, y1 = box
    sub = arr[y0:y1, x0:x1]
    sub[furniture_mask(sub)] = CLEAR


def main(folder: str) -> None:
    d = Path(folder)
    a = Image.open(d / "fpc_0001-0023_revA.png").convert("RGBA")
    arr = np.array(a)
    src = arr.copy()

    erase(arr, DINING)

    x0, y0, x1, y1 = ARMCHAIR
    dx, dy = ARMCHAIR_SHIFT
    piece = src[y0:y1, x0:x1]
    keep = furniture_mask(piece)
    erase(arr, ARMCHAIR)
    dest = arr[y0 + dy:y1 + dy, x0 + dx:x1 + dx]
    dest[keep] = piece[keep]

    b = Image.fromarray(arr)
    draw = ImageDraw.Draw(b)

    cx0, cy0, cx1, cy1 = CABINET
    draw.rectangle(CABINET, outline=INK, width=2)
    draw.line((cx0, cy0, cx1, cy1), fill=INK, width=2)
    draw.line((cx0, cy1, cx1, cy0), fill=INK, width=2)

    b.save(d / "fpc_0001-0023_revB.png")

    moved = (min(x0, x0 + dx), min(y0, y0 + dy), max(x1, x1 + dx), max(y1, y1 + dy))
    for name, box in [("removed", DINING), ("moved", moved), ("added", CABINET)]:
        mm = [round(v * MM_PER_PX, 1) for v in box]
        print(f"{name:8s} px {box}  mm {mm}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "samples/floorplancad")
