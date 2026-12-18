"""Compare extraction output with the hand written truth files in samples/.

Used by the accuracy test and by `python -m app.eval.score` to print a table.
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

from app.pipeline.analyze import analyze_file
from app.pipeline.titleblock import CORE_KEYS

ROOT = Path(__file__).resolve().parents[3]
SAMPLES = ROOT / "samples"

# (drawing file, truth file)
CASES = [
    ("bracket/BR-1042_revA.pdf", "bracket/BR-1042_revA.truth.json"),
    ("bracket/BR-1042_revB.pdf", "bracket/BR-1042_revB.truth.json"),
    ("bracket/BR-1042_revA.dxf", "bracket/BR-1042_revA.truth.json"),
    ("bracket/BR-1042_revB.dxf", "bracket/BR-1042_revB.truth.json"),
    ("flange/FL-2210_revA.pdf", "flange/FL-2210_revA.truth.json"),
    ("flange/FL-2210_revB.pdf", "flange/FL-2210_revB.truth.json"),
    ("flange/FL-2210_revA_scan.tif", "flange/FL-2210_revA.truth.json"),
    ("flange/FL-2210_revB_scan.tif", "flange/FL-2210_revB.truth.json"),
    ("gearbox/GB-3000_revA.pdf", "gearbox/GB-3000_revA.truth.json"),
    ("gearbox/GB-3000_revB.pdf", "gearbox/GB-3000_revB.truth.json"),
]


def norm(s) -> str:
    if s is None:
        return ""
    s = str(s).upper().replace("×", "X")
    return re.sub(r"\s+", "", s)


def score_case(res, truth: dict) -> dict:
    out = {"title_block": {}, "bom": {}, "callouts": {}}
    tb = {k: (f.value if f else None) for k, f in res.title_block.items()}
    for k in CORE_KEYS:
        if k in truth["title_block"]:
            out["title_block"][k] = norm(tb.get(k)) == norm(truth["title_block"][k])

    want = {r["item"]: r for r in truth["bom"]}
    got = {r.item: r for r in res.bom}
    fields = ["part_number", "description", "qty", "material", "parent_item"]
    cells_ok = cells_total = 0
    for item, w in want.items():
        g = got.get(item)
        for f in fields:
            cells_total += 1
            if g is not None and norm(getattr(g, f)) == norm(w[f]):
                cells_ok += 1
    out["bom"] = {
        "rows_found": len(set(want) & set(got)),
        "rows_expected": len(want),
        "extra_rows": len(set(got) - set(want)),
        "cell_accuracy": cells_ok / cells_total if cells_total else 1.0,
    }

    got_c = [norm(c.text) for c in res.callouts if c.kind != "balloon"]
    hits = 0
    missed = []
    for c in truth["callouts"]:
        if any(norm(c["text"]) in g or g in norm(c["text"]) and len(g) > 1 for g in got_c):
            hits += 1
        else:
            missed.append(c["text"])
    out["callouts"] = {"recall": hits / len(truth["callouts"]) if truth["callouts"] else 1.0, "missed": missed}
    return out


def run_all(gateway=None) -> list[tuple[str, dict]]:
    results = []
    for drawing, truth_file in CASES:
        truth = json.loads((SAMPLES / truth_file).read_text())
        with tempfile.TemporaryDirectory() as tmp:
            res = analyze_file(SAMPLES / drawing, tmp, gateway)
        results.append((drawing, score_case(res, truth)))
    return results


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    for drawing, s in run_all():
        if only and only not in drawing:
            continue
        tb = s["title_block"]
        bad = [k for k, ok in tb.items() if not ok]
        b = s["bom"]
        print(f"{drawing:38s} tb {sum(tb.values())}/{len(tb)} {bad or ''}")
        print(f"{'':38s} bom rows {b['rows_found']}/{b['rows_expected']} extra {b['extra_rows']} "
              f"cells {b['cell_accuracy']:.2f}")
        print(f"{'':38s} callouts {s['callouts']['recall']:.2f} missed {s['callouts']['missed']}")



# ---------------------------------------------------------------------------
# revision diff
# ---------------------------------------------------------------------------
DIFF_CASES = [
    ("bracket", "bracket/BR-1042_revA.pdf", "bracket/BR-1042_revB.pdf"),
    ("flange", "flange/FL-2210_revA.pdf", "flange/FL-2210_revB.pdf"),
    ("flange", "flange/FL-2210_revA_scan.tif", "flange/FL-2210_revB_scan.tif"),
    ("gearbox", "gearbox/GB-3000_revA.pdf", "gearbox/GB-3000_revB.pdf"),
    ("floorplan", "floorplan/plan01_revA.svg", "floorplan/plan01_revB.svg"),
    ("floorplan", "floorplan/plan01_revA.png", "floorplan/plan01_revB.png"),
    ("floorplancad", "floorplancad/fpc_0001-0023_revA.png", "floorplancad/fpc_0001-0023_revB.png"),
]


def _boxes_touch(a, b, pad=2.0):
    return not (a[2] + pad < b[0] or b[2] + pad < a[0] or a[3] + pad < b[1] or b[3] + pad < a[1])


def score_diff(d: dict, exp: dict) -> dict:
    found, total, missed = 0, 0, []
    # title block
    for k, (before, after) in exp.get("title_block", {}).items():
        total += 1
        if any(c["field"] == k and norm(c["before"]) == norm(before) and norm(c["after"]) == norm(after)
               for c in d["title_block"]):
            found += 1
        else:
            missed.append(f"tb {k}")
    # parts list
    for e in exp.get("bom_changed", []):
        total += 1
        ok = False
        for c in d["bom"]["changed"]:
            same_row = (e.get("part_number") and norm(c["part_number"]) == norm(e["part_number"])) or \
                       (e.get("item") and c["item_b"] == e["item"])
            if same_row and any(f["field"] == e["field"] and norm(f["before"]) == norm(e["before"])
                                and norm(f["after"]) == norm(e["after"]) for f in c["changes"]):
                ok = True
        found += ok
        if not ok:
            missed.append(f"bom {e}")
    for pn in exp.get("bom_added", []):
        total += 1
        ok = any(norm(r["part_number"]) == norm(pn) for r in d["bom"]["added"])
        found += ok
        if not ok:
            missed.append(f"bom added {pn}")
    for pn in exp.get("bom_removed", []):
        total += 1
        ok = any(norm(r["part_number"]) == norm(pn) for r in d["bom"]["removed"])
        found += ok
        if not ok:
            missed.append(f"bom removed {pn}")
    for before, after in exp.get("callouts_changed", []):
        total += 1
        ok = any(norm(c["before"]) == norm(before) and norm(c["after"]) == norm(after) for c in d["callouts"]["changed"])
        found += ok
        if not ok:
            missed.append(f"callout {before} -> {after}")
    meta = (found, total)
    # geometry
    g_found = g_type = 0
    regions = [g for g in d["geometry"] if "bbox_mm" in g]
    for e in exp.get("geometry", []):
        hits = [g for g in regions if _boxes_touch(g["bbox_mm"], e["bbox"])]
        if hits:
            g_found += 1
            g_type += any(g["change"] == e["change"] for g in hits)
        else:
            missed.append(f"geometry {e['change']} {e['bbox']}")
    n_geo = len(exp.get("geometry", []))
    return {
        "meta_recall": meta[0] / meta[1] if meta[1] else None,
        "geometry_recall": g_found / n_geo if n_geo else None,
        "geometry_type_match": g_type / n_geo if n_geo else None,
        "regions_reported": len(regions),
        "missed": missed,
    }


def run_diffs(gateway=None) -> list[tuple[str, dict, dict]]:
    from app.pipeline.diff import diff_documents

    expected = json.loads((SAMPLES / "expected_changes.json").read_text())
    out = []
    for key, fa, fb in DIFF_CASES:
        with tempfile.TemporaryDirectory() as tmp:
            ra = analyze_file(SAMPLES / fa, Path(tmp) / "a", gateway)
            rb = analyze_file(SAMPLES / fb, Path(tmp) / "b", gateway)
            d = diff_documents(ra, rb)
        exp = dict(expected[key])
        if fa.endswith((".tif", ".png")):
            pass  # same expectations, the scan just has to find them through OCR
        out.append((f"{fa} vs {Path(fb).name}", score_diff(d, exp), d))
    return out


def main_diff():
    for name, s, d in run_diffs():
        print(name)
        print(f"   meta {s['meta_recall']}  geometry {s['geometry_recall']} type {s['geometry_type_match']} "
              f"regions {s['regions_reported']}")
        if s["missed"]:
            print("   missed:", s["missed"])
        for line in d["summary"]:
            print("   -", line)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "diff":
        main_diff()
    else:
        main()
