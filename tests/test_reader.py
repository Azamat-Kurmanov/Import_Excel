from datetime import datetime
from decimal import Decimal

import openpyxl
import pytest
from openpyxl.styles import Alignment

from conftest import SOURCE
from ecc_import import reader


def sheet(tmp_path, cells, merge=(), indents=(), name="Лист"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = name
    for ref, v in cells.items():
        ws[ref] = v
    for ref, n in dict(indents).items():
        ws[ref].alignment = Alignment(indent=n)
    for m in merge:
        ws.merge_cells(m)
    wb.save(tmp_path / "b.xlsx")
    return list(reader.read_sheets(tmp_path / "b.xlsx"))[0]


def test_values_as_is(tmp_path):
    s = sheet(tmp_path, {"A1": "203 883", "B1": 0.1, "C1": 0, "D1": 7.0, "E1": True})
    assert s.rows == {1: {"A": "203 883", "B": Decimal("0.1"), "C": Decimal(0), "D": Decimal(7), "E": "TRUE"}}
    assert (s.no, s.name, s.cells, s.errors) == (1, "Лист", 5, [])


def test_whitespace_only_counted(tmp_path):
    s = sheet(tmp_path, {"A1": "   ", "B2": "x"})
    assert s.rows == {2: {"B": "x"}}
    assert (s.cells, s.blank) == (1, 1)


def test_indent_kept(tmp_path):
    assert sheet(tmp_path, {"A5": "x", "A6": "y"}, indents={"A5": 4}).indents == {5: {"A": 4}}


def test_datetime_as_iso_text(tmp_path):
    s = sheet(tmp_path, {"A1": datetime(2026, 3, 1)})
    assert s.rows[1]["A"] == "2026-03-01T00:00:00"
    assert s.errors == []


def test_formula_without_cached_value(tmp_path):
    assert sheet(tmp_path, {"A1": 1, "B2": "=1+1"}).errors == ["B2: формула без сохранённого значения"]


def test_hash_ignores_number_form_but_not_value():
    h = reader.content_hash
    assert h({1: {"A": Decimal("100")}}) == h({1: {"A": Decimal("100.0")}})
    assert h({1: {"A": Decimal("100")}}) != h({1: {"A": "100"}})
    assert h({1: {"A": Decimal("100")}}) != h({1: {"A": Decimal("101")}})
    assert h({1: {"A": "x"}}) != h({1: {"B": "x"}})


def test_merged_limited_to_used_area(tmp_path):
    assert sheet(tmp_path, {"A1": "x", "B2": 1}, merge=["A1:B1", "F9:G9"]).merged == ["A1:B1"]


def test_merged_crossing_used_area_kept(tmp_path):
    assert sheet(tmp_path, {"A1": "x", "B2": 1}, merge=["A1:F1"]).merged == ["A1:F1"]


def test_not_excel(tmp_path):
    (tmp_path / "b.xlsx").write_text("не книга")
    with pytest.raises(reader.BadFile, match="не удалось прочитать"):
        list(reader.read_sheets(tmp_path / "b.xlsx"))


def test_source_file():
    sheets = list(reader.read_sheets(SOURCE))
    assert len(sheets) == 92
    assert sum(isinstance(v, Decimal) for s in sheets for r in s.rows.values() for v in r.values()) == 379383
    assert all(not s.errors for s in sheets)
    assert sheets[70].blank > 400_000
    assert sheets[0].rows[4]["C"] == Decimal("366.491683565948")
