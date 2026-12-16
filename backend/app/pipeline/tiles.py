"""Deep Zoom (DZI) tiles so the browser only loads what is on screen.

A 200 dpi A1 scan is around 6600 x 4700 px; sending that as one PNG makes the
viewer slow and blurry when zoomed. OpenSeadragon reads this layout directly.
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image

TILE = 254
OVERLAP = 1
FORMAT = "png"   # drawings are mostly thin lines, jpeg smears them


def make_dzi(image_path: str | Path, out_dir: str | Path, name: str) -> tuple[Path, int, int]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    img = Image.open(image_path).convert("L")
    w, h = img.size
    max_level = math.ceil(math.log2(max(w, h)))
    files = out_dir / f"{name}_files"
    level_img = img
    for level in range(max_level, -1, -1):
        lw, lh = level_img.size
        d = files / str(level)
        d.mkdir(parents=True, exist_ok=True)
        for col in range(math.ceil(lw / TILE)):
            for row in range(math.ceil(lh / TILE)):
                x0 = max(col * TILE - OVERLAP, 0)
                y0 = max(row * TILE - OVERLAP, 0)
                x1 = min((col + 1) * TILE + OVERLAP, lw)
                y1 = min((row + 1) * TILE + OVERLAP, lh)
                level_img.crop((x0, y0, x1, y1)).save(d / f"{col}_{row}.{FORMAT}", optimize=False)
        if level:
            level_img = level_img.resize((max(1, math.ceil(lw / 2)), max(1, math.ceil(lh / 2))), Image.LANCZOS)
    dzi = out_dir / f"{name}.dzi"
    dzi.write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<Image xmlns="http://schemas.microsoft.com/deepzoom/2008" Format="{FORMAT}" Overlap="{OVERLAP}" '
        f'TileSize="{TILE}"><Size Width="{w}" Height="{h}"/></Image>\n'
    )
    return dzi, w, h
