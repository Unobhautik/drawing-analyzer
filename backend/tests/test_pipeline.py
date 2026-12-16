"""Smaller checks on the pipeline pieces, using the bracket sample."""
import json

from app.pipeline.analyze import prepare_sheet, read_sheet, save_sheet, sheet_from_dict, sheet_to_dict, to_jsonable
from app.pipeline.loaders import detect_type, load_sheets


def test_detect_type(samples):
    assert detect_type(samples / "bracket/BR-1042_revA.pdf") == "vector"
    assert detect_type(samples / "floorplan/plan01_revA.svg") == "vector"
    assert detect_type(samples / "bracket/BR-1042_revA.dxf") == "dxf"
    assert detect_type(samples / "flange/FL-2210_revA_scan.tif") == "raster"


def test_vector_pdf_keeps_text_and_coordinates(samples, tmp_path):
    sheets = load_sheets(samples / "bracket/BR-1042_revA.pdf", tmp_path)
    assert len(sheets) == 1
    sh = sheets[0]
    assert sh.kind == "vector" and sh.units == "pt"
    # A3 landscape in points
    assert abs(sh.width - 1190.55) < 1 and abs(sh.height - 841.89) < 1
    assert any("BR-1042" in w.text for w in sh.words)
    for w in sh.words[:20]:
        x0, y0, x1, y1 = w.bbox
        assert 0 <= x0 < x1 <= sh.width and 0 <= y0 < y1 <= sh.height


def test_parts_list_and_title_block_are_split(samples, tmp_path):
    sh = prepare_sheet(load_sheets(samples / "bracket/BR-1042_revA.pdf", tmp_path)[0])
    roles = sorted(t.kind for t in sh.tables if t.kind in ("bom", "title_block"))
    assert roles == ["bom", "title_block"]


def test_checkpoint_round_trip(samples, tmp_path):
    sh = prepare_sheet(load_sheets(samples / "flange/FL-2210_revA_scan.tif", tmp_path)[0])
    path = tmp_path / "sheet.json"
    save_sheet(sh, path)
    back = read_sheet(path)
    assert json.dumps(sheet_to_dict(back), default=to_jsonable) == json.dumps(sheet_to_dict(sh), default=to_jsonable)
    # row tolerance is in sheet units and has to survive, scans use pixels
    assert all(t.row_tol == o.row_tol for t, o in zip(back.tables, sh.tables))
    assert sheet_from_dict(sheet_to_dict(sh)).mm_per_unit == sh.mm_per_unit


def test_ocr_punctuation_in_part_number_is_not_a_change():
    from app.pipeline.diff import _ocr_noise
    from app.pipeline.types import BomRow

    def row(pn, method):
        return BomRow(item="2", part_number=pn, description=None, qty=6, material=None, parent_item=None,
                      sheet=0, bbox=(0, 0, 1, 1), cells={}, method=method, confidence=0.9)

    assert _ocr_noise(row("ST-M1.6x90", "ocr"), row("ST-M16x90", "ocr"), "ST-M1.6x90", "ST-M16x90")
    # vector text is exact, so the same difference there is real
    assert not _ocr_noise(row("ST-M1.6x90", "vector"), row("ST-M16x90", "vector"), "ST-M1.6x90", "ST-M16x90")
    assert not _ocr_noise(row("ST-M12x90", "ocr"), row("ST-M16x90", "ocr"), "ST-M12x90", "ST-M16x90")
