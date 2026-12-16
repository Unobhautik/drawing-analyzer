"""Dimensions, tolerances, GD&T frames, notes and balloons.

Works on the words that are not part of the title block or BOM. Nearby words
on one baseline are merged into phrases first (a GD&T frame is usually several
separate strings in little boxes), then each phrase is classified with a small
regex grammar. Each callout keeps its own box plus, where we can find one, the
point its leader line touches on the geometry.
"""
from __future__ import annotations

import math
import re

from .types import BBox, Callout, Sheet, Word, center, union

GDT_SYMBOLS = "⌖⊕⏥▱⊥∥∠○◎⌭⌒⌓↗⌯⏤"

NUM = r"\d+(?:\.\d+)?|\.\d+"
RE_HOLE = re.compile(rf"^(\d+)\s*[Xx×]\s*([Ø⌀]|DIA\.?\s*)?\s*({NUM})(.*)$")
RE_THREAD = re.compile(rf"^(?:(\d+)\s*[Xx×]\s*)?M({NUM})(?:\s*[xX×]\s*({NUM}))?(.*)$")
RE_DIM = re.compile(
    rf"^([Ø⌀R]|SR|DIA\.?\s*)?\s*({NUM})\s*"
    rf"(?:±\s*({NUM})|\+\s*({NUM})\s*/\s*-\s*({NUM})|\+\s*({NUM})\s*/\s*0)?"
    r"\s*([A-Za-z]{1,3}\d{0,2}|PCD|TYP\.?|REF\.?|MAX\.?|MIN\.?)?\s*$"
)
RE_NOTE = re.compile(r"^\d+[.)]\s+\S")


def _phrases(words: list[Word]) -> list[list[Word]]:
    """Merge words that sit on the same baseline with a small gap."""
    words = sorted(words, key=lambda w: (w.angle, round(center(w.bbox)[1]), w.bbox[0]))
    groups: list[list[Word]] = []
    for w in words:
        if groups:
            g = groups[-1]
            last = g[-1]
            h = max(last.size, w.size, 4.0)
            same_line = abs(center(last.bbox)[1] - center(w.bbox)[1]) < 0.35 * h
            gap = w.bbox[0] - last.bbox[2]
            if last.angle == w.angle == 0 and same_line and -0.5 * h < gap < 1.4 * h:
                g.append(w)
                continue
        groups.append([w])
    return groups


def fix_ocr_symbols(text: str) -> str:
    """OCR reads the diameter sign as a zero or the letter O ("080" for Ø80).
    A leading 0 in front of two or more digits is never a real dimension."""
    return re.sub(r"(?<![\d.])[0O](?=\d{2,}(?![\d]))", "Ø", text)


def _f(v):
    return float(v) if v not in (None, "") else None


def classify(text: str) -> dict | None:
    t = re.sub(r"\s+", " ", text.replace("⌀", "Ø")).strip()
    if not t:
        return None
    if t[0] in GDT_SYMBOLS:
        m = re.search(NUM, t[1:])
        return {"kind": "gdt", "nominal": _f(m.group()) if m else None, "prefix": t[0]}
    m = RE_HOLE.match(t)
    if m:
        return {"kind": "hole", "count": int(m.group(1)), "nominal": _f(m.group(3)), "prefix": "Ø"}
    m = RE_THREAD.match(t)
    tail = re.sub(r"[\s-]", "", m.group(4) or "").upper() if m else ""
    if m and (tail in ("", "THRU", "TAP") or re.fullmatch(r"\d[GHgh](THRU)?", tail)):
        return {"kind": "thread", "count": int(m.group(1)) if m.group(1) else None,
                "nominal": _f(m.group(2)), "prefix": "M"}
    m = RE_DIM.match(t)
    if m:
        pre = (m.group(1) or "").strip().upper()
        pre = "Ø" if pre.startswith(("Ø", "DIA")) else (pre or None)
        tol_p = _f(m.group(3)) or _f(m.group(4)) or _f(m.group(6))
        tol_m = _f(m.group(3)) if m.group(3) else (_f(m.group(5)) if m.group(5) else (0.0 if m.group(6) else None))
        if m.group(3) is None and m.group(4) is None and m.group(6) is None:
            tol_p = tol_m = None
        return {"kind": "dimension", "nominal": _f(m.group(2)), "tol_plus": tol_p, "tol_minus": tol_m,
                "prefix": pre}
    if RE_NOTE.match(t) or (len(t) > 12 and sum(ch.isalpha() for ch in t) > 6):
        return {"kind": "note"}
    return None


def _leader_anchor(bbox: BBox, segments: list[tuple], reach: float) -> tuple[float, float] | None:
    """If a line starts at the text box, return its other end."""
    best, best_d = None, reach
    x0, y0, x1, y1 = bbox
    for sx0, sy0, sx1, sy1 in segments:
        length = math.hypot(sx1 - sx0, sy1 - sy0)
        if length < reach * 0.8:
            continue
        for (ax, ay), (bx, by) in (((sx0, sy0), (sx1, sy1)), ((sx1, sy1), (sx0, sy0))):
            dx = max(x0 - ax, 0, ax - x1)
            dy = max(y0 - ay, 0, ay - y1)
            d = math.hypot(dx, dy)
            if d < best_d:
                best, best_d = (bx, by), d
    return best


def extract_callouts(sheet: Sheet, words: list[Word], bom_items: set[str]) -> list[Callout]:
    out: list[Callout] = []
    used: set[int] = set()
    unit_mm = 1 / sheet.mm_per_unit

    # balloons: a small circle with an item number inside it
    for cx, cy, r in sheet.circles:
        if not (2.5 * unit_mm <= r <= 7 * unit_mm):
            continue
        for i, w in enumerate(words):
            wx, wy = center(w.bbox)
            if math.hypot(wx - cx, wy - cy) < r * 0.7 and w.text.strip() in bom_items:
                out.append(Callout(kind="balloon", text=w.text.strip(), sheet=sheet.index,
                                   bbox=(cx - r, cy - r, cx + r, cy + r),
                                   anchor=_leader_anchor((cx - r, cy - r, cx + r, cy + r), sheet.segments,
                                                         1.5 * unit_mm),
                                   method=w.method, confidence=w.conf))
                used.add(i)
                break

    rest = [w for i, w in enumerate(words) if i not in used]
    in_notes = False
    for group in _phrases(rest):
        text = " ".join(w.text for w in group)
        if group[0].method == "ocr":
            text = fix_ocr_symbols(text)
        if text.upper().startswith("NOTES"):
            in_notes = True
            continue
        info = classify(text)
        if not info:
            continue
        if in_notes and RE_NOTE.match(text):
            info = {"kind": "note"}
        bbox = union([w.bbox for w in group])
        anchor = None
        if info["kind"] != "note":
            anchor = _leader_anchor(bbox, sheet.segments, 2.0 * unit_mm)
        out.append(Callout(
            kind=info["kind"], text=re.sub(r"\s+", " ", text.replace("⌀", "Ø")).strip(), sheet=sheet.index,
            bbox=bbox, nominal=info.get("nominal"), tol_plus=info.get("tol_plus"),
            tol_minus=info.get("tol_minus"), prefix=info.get("prefix"), count=info.get("count"),
            anchor=anchor, method=group[0].method, confidence=round(min(w.conf for w in group), 3),
        ))
    return out
