"""Compare two revisions of a drawing.

Three layers, cheapest first:

1. Title block: field by field string compare.
2. Parts list: rows matched by part number, then by item number, then by a
   fuzzy description match. Field changes are reported per row.
3. Callouts and geometry: callouts are matched by kind and position. Geometry
   is compared on vector primitives when both sheets are vector, otherwise on
   aligned raster images. Changed primitives are clustered into regions so the
   viewer can draw a box per change instead of hundreds of tiny marks.

Everything ends up in one plain dict that the API stores as JSON, plus a list
of short sentences for people who just want to read what changed.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

import cv2
import numpy as np
from rapidfuzz import fuzz
try:
    from scipy.spatial import cKDTree
except ImportError:  # the slimmed serverless build leaves scipy out
    cKDTree = None

from .types import BomRow, Callout, DocResult, Sheet, center, overlap

TB_KEYS = ["title", "part_number", "revision", "material", "scale", "units", "drawn_by", "date", "finish", "sheet"]
TB_NAMES = {"part_number": "part number", "drawn_by": "drawn by"}
BOM_FIELDS = ["part_number", "description", "qty", "material", "parent_item"]


def _n(v) -> str:
    if v in (None, ""):
        return ""
    t = str(v).upper()
    if not re.fullmatch(r"\s*\d+\s*:\s*\d+\s*", t):  # keep scales like 1:2, a stray colon elsewhere is noise
        t = t.replace(":", " ")
    return " ".join(t.split())


# ---------------------------------------------------------------------------
# title block
# ---------------------------------------------------------------------------
def diff_title_block(a: DocResult, b: DocResult) -> list[dict]:
    out = []
    for k in TB_KEYS:
        fa, fb = a.title_block.get(k), b.title_block.get(k)
        va, vb = (fa.value if fa else None), (fb.value if fb else None)
        if _n(va) != _n(vb):
            out.append({"field": k, "before": va, "after": vb,
                        "bbox_a": list(fa.bbox) if fa and fa.bbox else None, "sheet_a": fa.sheet if fa else None,
                        "bbox_b": list(fb.bbox) if fb and fb.bbox else None, "sheet_b": fb.sheet if fb else None})
    return out


# ---------------------------------------------------------------------------
# parts list
# ---------------------------------------------------------------------------
def match_bom(a: list[BomRow], b: list[BomRow]) -> tuple[list[tuple[BomRow, BomRow, str]], list[BomRow], list[BomRow]]:
    left, right = list(a), list(b)
    pairs = []

    def take(key_fn, how):
        nonlocal left, right
        index = {}
        for r in right:
            k = key_fn(r)
            if k:
                index.setdefault(k, []).append(r)
        still = []
        for r in left:
            k = key_fn(r)
            cands = index.get(k) if k else None
            if cands:
                m = cands.pop(0)
                pairs.append((r, m, how))
                right.remove(m)
            else:
                still.append(r)
        left = still

    take(lambda r: _n(r.part_number), "part_number")
    # OCR can garble a part number slightly ("ST-M1.6x90"); a close match still
    # beats pairing by item number, which shifts whenever a row is removed
    for r in list(left):
        if not r.part_number:
            continue
        best, score = None, 0
        for m in right:
            if m.part_number:
                sc = fuzz.ratio(_n(r.part_number), _n(m.part_number))
                if sc > score:
                    best, score = m, sc
        if best is not None and score >= 88:
            pairs.append((r, best, "part_number_fuzzy"))
            left.remove(r)
            right.remove(best)
    take(lambda r: r.item, "item")
    # last resort: similar description
    for r in list(left):
        best, score = None, 0
        for m in right:
            s = fuzz.token_sort_ratio(_n(r.description), _n(m.description))
            if s > score:
                best, score = m, s
        if best is not None and score >= 85:
            pairs.append((r, best, "description"))
            left.remove(r)
            right.remove(best)
    return pairs, right, left  # matched, added, removed


def _ocr_noise(ra: BomRow, rb: BomRow, va, vb) -> bool:
    """On scans a stray speck often lands as a dot or dash inside a part number
    (ST-M1.6x90 for ST-M16x90). If either side was read by OCR and the two only
    differ in punctuation, don't report it as an engineering change."""
    if "ocr" not in (ra.method or "") + (rb.method or ""):
        return False
    strip = lambda v: re.sub(r"[^A-Z0-9]", "", _n(v))
    return strip(va) == strip(vb)


def diff_bom(a: DocResult, b: DocResult) -> dict:
    pairs, added, removed = match_bom(a.bom, b.bom)
    changed = []
    renumbered = []
    for ra, rb, how in pairs:
        fields = []
        for f in BOM_FIELDS:
            va, vb = getattr(ra, f), getattr(rb, f)
            if _n(va) == _n(vb):
                continue
            if f == "part_number" and _ocr_noise(ra, rb, va, vb):
                continue
            fields.append({"field": f, "before": va, "after": vb})
        if ra.item != rb.item:
            renumbered.append({"part_number": rb.part_number, "before": ra.item, "after": rb.item})
        if fields:
            changed.append({"item_a": ra.item, "item_b": rb.item, "part_number": rb.part_number or ra.part_number,
                            "matched_by": how, "changes": fields,
                            "sheet_a": ra.sheet, "bbox_a": list(ra.bbox), "sheet_b": rb.sheet, "bbox_b": list(rb.bbox)})
    row = lambda r: {"item": r.item, "part_number": r.part_number, "description": r.description, "qty": r.qty,
                     "material": r.material, "sheet": r.sheet, "bbox": list(r.bbox)}
    return {"changed": changed, "added": [row(r) for r in added], "removed": [row(r) for r in removed],
            "renumbered": renumbered}


# ---------------------------------------------------------------------------
# callouts
# ---------------------------------------------------------------------------
def _cpos(c: Callout, mm: float) -> tuple[float, float]:
    x, y = center(c.bbox)
    return x * mm, y * mm


def diff_callouts(a: DocResult, b: DocResult, shift_mm=(0.0, 0.0), reach_mm: float = 12.0) -> dict:
    """Match callouts of the same kind that sit in about the same place."""
    mm_a = a.sheets[0].mm_per_unit if a.sheets else 1.0
    mm_b = b.sheets[0].mm_per_unit if b.sheets else 1.0
    ca = [c for c in a.callouts if c.kind != "note"]
    cb = [c for c in b.callouts if c.kind != "note"]
    used = set()
    changed, removed = [], []
    for c in ca:
        xa, ya = _cpos(c, mm_a)
        best, best_d = None, reach_mm
        for j, d in enumerate(cb):
            if j in used or d.kind != c.kind or d.sheet != c.sheet:
                continue
            xb, yb = _cpos(d, mm_b)
            dist = math.hypot(xb - shift_mm[0] - xa, yb - shift_mm[1] - ya)
            # an exact text match is a much better partner than a near one
            if _n(d.text) == _n(c.text):
                dist *= 0.2
            if dist < best_d:
                best, best_d = j, dist
        if best is None:
            removed.append(c)
            continue
        used.add(best)
        d = cb[best]
        if _n(d.text) != _n(c.text):
            changed.append((c, d))
    added = [d for j, d in enumerate(cb) if j not in used]

    # notes: compare by note number
    def notes(doc):
        out = {}
        for c in doc.callouts:
            if c.kind == "note":
                key = c.text.split(" ", 1)[0].rstrip(".)")
                out[key] = c
        return out

    na, nb = notes(a), notes(b)
    for k in sorted(set(na) | set(nb)):
        x, y = na.get(k), nb.get(k)
        if x and y and _n(x.text) != _n(y.text):
            changed.append((x, y))
        elif x and not y:
            removed.append(x)
        elif y and not x:
            added.append(y)

    co = lambda c: {"kind": c.kind, "text": c.text, "sheet": c.sheet, "bbox": list(c.bbox)}
    return {
        "changed": [{"kind": x.kind, "before": x.text, "after": y.text, "detail": _callout_detail(x, y),
                     "sheet_a": x.sheet, "bbox_a": list(x.bbox), "sheet_b": y.sheet, "bbox_b": list(y.bbox)}
                    for x, y in changed],
        "added": [co(c) for c in added],
        "removed": [co(c) for c in removed],
    }


def _tol(c: Callout) -> str | None:
    if c.tol_plus is None and c.tol_minus is None:
        return None
    if c.tol_plus == c.tol_minus:
        return f"±{c.tol_plus:g}"
    return f"+{c.tol_plus or 0:g}/-{c.tol_minus or 0:g}"


def _callout_detail(x: Callout, y: Callout) -> str:
    if x.count is not None and y.count is not None and x.count != y.count and x.nominal == y.nominal:
        return f"hole count {x.count} to {y.count}"
    if x.nominal == y.nominal and _tol(x) != _tol(y):
        return f"tolerance {_tol(x) or 'none'} to {_tol(y) or 'none'}"
    if x.nominal is not None and y.nominal is not None and x.nominal != y.nominal:
        return f"value {x.nominal:g} to {y.nominal:g}"
    return "text changed"


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------
@dataclass
class Region:
    change: str          # added | removed | moved | changed
    bbox_mm: tuple       # in revision A's sheet, mm from top left
    size: int            # number of primitives or changed pixels


def _masked(box_mm, masks_mm) -> bool:
    c = center(box_mm)
    return any(m[0] <= c[0] <= m[2] and m[1] <= c[1] <= m[3] for m in masks_mm)


def _table_masks(sheet: Sheet, pad_mm=1.0) -> list[tuple]:
    k = sheet.mm_per_unit
    return [(t.bbox[0] * k - pad_mm, t.bbox[1] * k - pad_mm, t.bbox[2] * k + pad_mm, t.bbox[3] * k + pad_mm)
            for t in sheet.tables if t.kind in ("title_block", "bom")]


def _primitives(sheet: Sheet) -> list[tuple[str, tuple, tuple]]:
    """(kind, feature vector in mm, bbox in mm). Segments get a canonical
    endpoint order so A->B and B->A compare equal."""
    k = sheet.mm_per_unit
    masks = _table_masks(sheet)
    out = []
    for x0, y0, x1, y1 in sheet.segments:
        p, q = (x0 * k, y0 * k), (x1 * k, y1 * k)
        if math.hypot(q[0] - p[0], q[1] - p[1]) < 0.3:
            continue
        if q < p:
            p, q = q, p
        box = (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]))
        if _masked(box, masks):
            continue
        out.append(("seg", (*p, *q), box))
    for cx, cy, r in sheet.circles:
        box = ((cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k)
        if _masked(box, masks):
            continue
        out.append(("circle", (cx * k, cy * k, r * k), box))
    return out


def _estimate_shift(pa, pb) -> tuple[float, float]:
    """Translation that best maps A onto B, by voting over pairs of circle
    centres with the same radius. Most revisions keep the views where they were, so this
    is usually (0, 0), but a re-exported drawing can be offset."""
    votes: dict[tuple, int] = {}
    ca = [f for k, f, _ in pa if k == "circle"]
    cb = [f for k, f, _ in pb if k == "circle"]
    for x in ca:
        for y in cb:
            if abs(x[2] - y[2]) < 0.2:
                key = (round((y[0] - x[0]) * 2) / 2, round((y[1] - x[1]) * 2) / 2)
                votes[key] = votes.get(key, 0) + 1
    if not votes:
        return 0.0, 0.0
    best = max(votes.items(), key=lambda kv: (kv[1], -abs(kv[0][0]) - abs(kv[0][1])))
    return best[0] if best[1] >= 2 else (0.0, 0.0)


def _unmatched(src, dst, shift, tol):
    """Primitives of `src` with no partner in `dst` (after shifting src)."""
    out = []
    for kind in ("seg", "circle"):
        s = [(f, b) for k, f, b in src if k == kind]
        d = [f for k, f, _ in dst if k == kind]
        if not s:
            continue
        if not d:
            out += [(kind, f, b) for f, b in s]
            continue
        dx, dy = shift
        if kind == "seg":
            moved = np.array([(f[0] + dx, f[1] + dy, f[2] + dx, f[3] + dy) for f, _ in s])
        else:
            moved = np.array([(f[0] + dx, f[1] + dy, f[2]) for f, _ in s])
        dist = _nearest(np.array(d, dtype=float), moved)
        out += [(kind, f, b) for (f, b), dd in zip(s, dist) if dd > tol]
    return out


def _nearest(ref: np.ndarray, q: np.ndarray) -> np.ndarray:
    """Distance from each row of q to its nearest row of ref."""
    if cKDTree is not None:
        return cKDTree(ref).query(q, k=1)[0]
    out = np.empty(len(q))
    step = max(1, 2_000_000 // max(len(ref), 1))  # keep the distance block small
    for i in range(0, len(q), step):
        block = q[i:i + step, None, :] - ref[None, :, :]
        out[i:i + step] = np.sqrt((block * block).sum(-1).min(1))
    return out


def _cluster(items: list[tuple], eps: float) -> list[list[tuple]]:
    """Group boxes that are within eps mm of each other (simple union find)."""
    n = len(items)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        for j in range(i + 1, n):
            if overlap(items[i][-1], items[j][-1], eps):
                parent[find(i)] = find(j)
    groups: dict[int, list] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(items[i])
    return list(groups.values())


def _box(group) -> tuple:
    return (min(g[-1][0] for g in group), min(g[-1][1] for g in group),
            max(g[-1][2] for g in group), max(g[-1][3] for g in group))


def _pair_moves(removed: list[Region], added: list[Region], max_dist=80.0) -> list[Region]:
    """A removed blob and an added blob of about the same size close together
    is one thing that moved."""
    out, used = [], set()
    for r in removed:
        rw, rh = r.bbox_mm[2] - r.bbox_mm[0], r.bbox_mm[3] - r.bbox_mm[1]
        best, best_d = None, max_dist
        for j, a in enumerate(added):
            if j in used:
                continue
            aw, ah = a.bbox_mm[2] - a.bbox_mm[0], a.bbox_mm[3] - a.bbox_mm[1]
            if not (0.7 <= (aw + 1) / (rw + 1) <= 1.4 and 0.7 <= (ah + 1) / (rh + 1) <= 1.4):
                continue
            d = math.dist(center(r.bbox_mm), center(a.bbox_mm))
            if d < best_d:
                best, best_d = j, d
        if best is None:
            out.append(r)
            continue
        used.add(best)
        a = added[best]
        box = (min(r.bbox_mm[0], a.bbox_mm[0]), min(r.bbox_mm[1], a.bbox_mm[1]),
               max(r.bbox_mm[2], a.bbox_mm[2]), max(r.bbox_mm[3], a.bbox_mm[3]))
        out.append(Region("moved", box, r.size + a.size))
    out += [a for j, a in enumerate(added) if j not in used]
    return out


def _merge_overlapping(regions: list[Region], pad=1.0) -> list[Region]:
    """Overlapping added/removed blobs at the same spot are one 'changed' area."""
    merged = True
    regions = list(regions)
    while merged:
        merged = False
        for i in range(len(regions)):
            for j in range(i + 1, len(regions)):
                a, b = regions[i], regions[j]
                if overlap(a.bbox_mm, b.bbox_mm, pad):
                    kind = a.change if a.change == b.change else ("moved" if "moved" in (a.change, b.change) else "changed")
                    box = (min(a.bbox_mm[0], b.bbox_mm[0]), min(a.bbox_mm[1], b.bbox_mm[1]),
                           max(a.bbox_mm[2], b.bbox_mm[2]), max(a.bbox_mm[3], b.bbox_mm[3]))
                    regions[i] = Region(kind, box, a.size + b.size)
                    regions.pop(j)
                    merged = True
                    break
            if merged:
                break
    return regions


def diff_vector(sa: Sheet, sb: Sheet, tol_mm=0.25, eps_mm=4.0) -> tuple[list[Region], tuple]:
    pa, pb = _primitives(sa), _primitives(sb)
    shift = _estimate_shift(pa, pb)
    gone = _unmatched(pa, pb, shift, tol_mm)
    new = _unmatched(pb, pa, (-shift[0], -shift[1]), tol_mm)
    # report B side boxes in A's frame
    new = [(k, f, (b[0] - shift[0], b[1] - shift[1], b[2] - shift[0], b[3] - shift[1])) for k, f, b in new]
    removed = [Region("removed", _box(g), len(g)) for g in _cluster(gone, eps_mm)]
    added = [Region("added", _box(g), len(g)) for g in _cluster(new, eps_mm)]
    regions = _merge_overlapping(_pair_moves(removed, added))
    return regions, shift


def _load_mm_image(sheet: Sheet, px_per_mm: float) -> np.ndarray:
    img = cv2.imread(sheet.image_path, cv2.IMREAD_GRAYSCALE)
    native = sheet.render_scale / sheet.mm_per_unit  # image px per mm
    k = px_per_mm / native
    if abs(k - 1) > 1e-3:
        img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    return img


def diff_raster(sa: Sheet, sb: Sheet, px_per_mm=6.0, min_area_mm2=4.0) -> tuple[list[Region], tuple]:
    """Image diff for scans. Both pages are resampled to the same mm scale,
    B is aligned onto A with ORB features and a partial affine fit, then ink
    present in one and not the other is grouped into regions."""
    ia, ib = _load_mm_image(sa, px_per_mm), _load_mm_image(sb, px_per_mm)
    orb = cv2.ORB_create(4000)
    ka, da = orb.detectAndCompute(ia, None)
    kb, db = orb.detectAndCompute(ib, None)
    warp = None
    if da is not None and db is not None and len(ka) > 10 and len(kb) > 10:
        matches = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(db, da)
        matches = sorted(matches, key=lambda m: m.distance)[:800]
        if len(matches) >= 10:
            src = np.float32([kb[m.queryIdx].pt for m in matches])
            dst = np.float32([ka[m.trainIdx].pt for m in matches])
            warp, _ = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=3.0)
    if warp is None:
        warp = np.float32([[1, 0, 0], [0, 1, 0]])
    ib_w = cv2.warpAffine(ib, warp, (ia.shape[1], ia.shape[0]), borderValue=255)

    def ink(img):
        bw = cv2.adaptiveThreshold(img, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 20)
        return cv2.morphologyEx(bw, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))  # drop speckle

    a_ink, b_ink = ink(ia), ink(ib_w)
    # a line that moved by a pixel or two is not a change
    grow = np.ones((5, 5), np.uint8)
    only_a = cv2.bitwise_and(a_ink, cv2.bitwise_not(cv2.dilate(b_ink, grow)))
    only_b = cv2.bitwise_and(b_ink, cv2.bitwise_not(cv2.dilate(a_ink, grow)))

    masks = [(m[0] * px_per_mm, m[1] * px_per_mm, m[2] * px_per_mm, m[3] * px_per_mm) for m in _table_masks(sa)]
    for x0, y0, x1, y1 in masks:
        for m in (only_a, only_b):
            m[int(y0):int(y1), int(x0):int(x1)] = 0

    regions = []
    for change, m in (("removed", only_a), ("added", only_b)):
        joined = cv2.dilate(m, np.ones((int(3 * px_per_mm),) * 2, np.uint8))
        n, _, st, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
        for i in range(1, n):
            x, y, w, h, _ = st[i]
            real = int(cv2.countNonZero(m[y:y + h, x:x + w]))
            if real / (px_per_mm ** 2) < min_area_mm2:
                continue
            pad = 1.5 * px_per_mm  # undo most of the dilation
            regions.append(Region(change, ((x + pad) / px_per_mm, (y + pad) / px_per_mm,
                                           (x + w - pad) / px_per_mm, (y + h - pad) / px_per_mm), real))
    removed = [r for r in regions if r.change == "removed"]
    added = [r for r in regions if r.change == "added"]
    shift = (-float(warp[0, 2]) / px_per_mm, -float(warp[1, 2]) / px_per_mm)
    return _merge_overlapping(_pair_moves(removed, added)), shift


def diff_geometry(a: DocResult, b: DocResult) -> list[dict]:
    out = []
    for sa, sb in zip(a.sheets, b.sheets):
        if sa.kind == "vector" and sb.kind == "vector":
            regions, shift = diff_vector(sa, sb)
            method = "vector"
        else:
            regions, shift = diff_raster(sa, sb)
            method = "raster"
        k = sa.mm_per_unit
        for r in sorted(regions, key=lambda r: (r.bbox_mm[1], r.bbox_mm[0])):
            box_a = [v / k for v in r.bbox_mm]
            out.append({"sheet": sa.index, "change": r.change, "method": method, "size": r.size,
                        "bbox_mm": [round(v, 2) for v in r.bbox_mm], "bbox_a": box_a,
                        "bbox_b": [(r.bbox_mm[0] + shift[0]) / sb.mm_per_unit, (r.bbox_mm[1] + shift[1]) / sb.mm_per_unit,
                                   (r.bbox_mm[2] + shift[0]) / sb.mm_per_unit, (r.bbox_mm[3] + shift[1]) / sb.mm_per_unit]})
    if len(a.sheets) != len(b.sheets):
        out.append({"sheet": min(len(a.sheets), len(b.sheets)), "change": "sheet_count", "method": "meta",
                    "before": len(a.sheets), "after": len(b.sheets)})
    return out


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------
def _v(x) -> str:
    return "blank" if x in (None, "") else str(x)


def summarize(d: dict) -> list[str]:
    lines = []
    for c in d["title_block"]:
        name = TB_NAMES.get(c["field"], c["field"])
        if c["field"] == "revision":
            lines.append(f"Revision {_v(c['before'])} to {_v(c['after'])}.")
        elif c["field"] == "material":
            lines.append(f"Material changed from {_v(c['before'])} to {_v(c['after'])}.")
        else:
            lines.append(f"Title block {name} changed from {_v(c['before'])} to {_v(c['after'])}.")

    bom = d["bom"]
    for c in bom["changed"]:
        who = f"Item {c['item_b']} ({c['part_number']})" if c["part_number"] else f"Item {c['item_b']}"
        parts = []
        for f in c["changes"]:
            if f["field"] == "qty":
                parts.append(f"qty {_v(f['before'])} to {_v(f['after'])}")
            elif f["field"] == "part_number":
                parts.append(f"part number {_v(f['before'])} to {_v(f['after'])}")
            elif f["field"] == "material":
                parts.append(f"material {_v(f['before'])} to {_v(f['after'])}")
            elif f["field"] == "description":
                parts.append(f"description now \"{_v(f['after'])}\"")
            elif f["field"] == "parent_item":
                parts.append(f"moved under {_v(f['after'])}")
        lines.append(f"{who}: {', '.join(parts)}.")
    for r in bom["added"]:
        lines.append(f"Added item {r['item']}: {_v(r['part_number'])} {_v(r['description'])}, qty {_v(r['qty'])}.")
    for r in bom["removed"]:
        lines.append(f"Removed item {r['item']}: {_v(r['part_number'])} {_v(r['description'])}.")
    if bom["renumbered"]:
        lines.append(f"{len(bom['renumbered'])} parts list items were renumbered.")

    co = d["callouts"]
    for c in co["changed"]:
        if c["kind"] == "note":
            lines.append(f"Note {c['before'].split(' ', 1)[0].rstrip('.')} reworded: \"{c['after']}\".")
        else:
            lines.append(f"{c['kind'].capitalize()} callout {c['before']} is now {c['after']} ({c['detail']}).")
    for verb, items in (("New", co["added"]), ("Removed", co["removed"])):
        by_kind: dict[str, list[str]] = {}
        for c in items:
            by_kind.setdefault(c["kind"], []).append(c["text"])
        for kind, texts in by_kind.items():
            label = {"gdt": "GD&T frame"}.get(kind, kind)
            plural = "s" if len(texts) > 1 else ""
            lines.append(f"{verb} {label}{plural}: " + ", ".join(texts[:6]) + ".")

    geo = [g for g in d["geometry"] if g["change"] != "sheet_count"]
    if geo:
        counts = {}
        for g in geo:
            counts[g["change"]] = counts.get(g["change"], 0) + 1
        bits = [f"{n} {k}" for k, n in sorted(counts.items())]
        lines.append(f"Geometry: {len(geo)} changed area{'s' if len(geo) != 1 else ''} ({', '.join(bits)}).")
    for g in d["geometry"]:
        if g["change"] == "sheet_count":
            lines.append(f"Sheet count changed from {g['before']} to {g['after']}.")
    if not lines:
        lines.append("No differences found.")
    return lines


def diff_documents(a: DocResult, b: DocResult) -> dict:
    geometry = diff_geometry(a, b)
    d = {
        "title_block": diff_title_block(a, b),
        "bom": diff_bom(a, b),
        "callouts": diff_callouts(a, b),
        "geometry": geometry,
    }
    d["summary"] = summarize(d)
    return d
