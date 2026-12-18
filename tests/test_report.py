import json
import time
from datetime import date
from decimal import Decimal as D

import openpyxl
import pytest

from conftest import ROOT, SOURCE
from ecc_import import normalize, report, store
from ecc_import.rules import Cell, Parsed

BASE = {"source": "BNS", "indicator": "GVA", "unit": "KZT_MLN"}
BY_REGION = {"filters": {"indicator": "GVA", "unit": "KZT_MLN"}, "rows": [{"axis": "region"}],
             "columns": [{"axis": "period"}], "decimals": 1}


@pytest.fixture
def put(conn):
    """put((оси, (начало, конец), значение), ...) записывает значения в базу"""
    def run(*items):
        conn.execute("""INSERT INTO core.sheet_template (code, source_id, signature, rules) VALUES ('t', 1, '{}', '{}');
                        INSERT INTO staging.import_file (file_name, file_hash, stored_path, release_date, status)
                        VALUES ('f', 'h', '', '2026-01-01', 'loaded');
                        INSERT INTO staging.import_sheet (file_id, sheet_no, sheet_name, template_id, status)
                        VALUES (1, 1, 's', 1, 'queued')""")
        cells = [Cell(f"C{n}", {**BASE, **axes, "period": tuple(map(date.fromisoformat, span))},
                      *((None, v) if isinstance(v, str) else (D(str(v)), None))) for n, (axes, span, v) in enumerate(items, 1)]
        store.save(conn, 1, Parsed(cells=cells))
    return run




Y24, Y25 = ("2024-01-01", "2024-12-31"), ("2025-01-01", "2025-12-31")
Q1, Q2, H1 = ("2025-01-01", "2025-03-31"), ("2025-04-01", "2025-06-30"), ("2025-01-01", "2025-06-30")


def test_pivot_order_by_dictionaries(conn, put):
    put(({"region": "35"}, Y25, 3), ({"region": "10"}, Y25, 2), ({"region": "10"}, Y24, 1))
    t = report.build(conn, BY_REGION)
    assert t.col_headers == [("2024 год",), ("2025 год",)]
    assert t.row_headers == [("Абай",), ("Карагандинская",)]
    assert t.cells == [[1, 2], [None, 3]]


def test_list_filter_sets_order_and_keeps_totals(conn, put):
    put(({"region": "0", "activity": "OKED:A"}, Y25, 1), ({"region": "0", "activity": "AGG:INDUSTRY"}, Y25, 2),
        ({"region": "0"}, Y25, 3), ({"region": "0", "activity": "OKED:B"}, Y25, 4))
    t = report.build(conn, {"filters": {"indicator": "GVA", "activity": [None, "AGG:INDUSTRY", "OKED:A"]},
                            "rows": [{"axis": "activity"}], "columns": [{"axis": "period"}]})
    assert [r[0] for r in t.row_headers] == ["Всего", "Промышленность", "Сельское, лесное и рыбное хозяйство"]
    assert t.cells == [[3], [2], [1]]


def test_exclude(conn, put):
    """Итог показателя без отраслей не нужен, а строки отраслей нужны."""
    put(({"region": "0", "activity": "OKED:A"}, Y25, 1), ({"region": "0"}, Y25, 3), ({"region": "0", "indicator": "GRP"}, Y25, 5))
    spec = {"filters": {"indicator": ["GRP", "GVA"]}, "rows": [{"axis": "region"}],
            "columns": [{"axis": "indicator"}, {"axis": "activity"}]}
    assert report.build(conn, {**spec, "exclude": [{"indicator": "GVA", "activity": None}]}).cells == [[5, 1]]
    with pytest.raises(report.ReportError, match="Неизвестный разрез"):
        report.build(conn, {**spec, "exclude": [{"ACTIVTY": None}]})


def test_dash_is_dash(conn, put):
    put(({"region": "10"}, Y25, "-"), ({"region": "10"}, Y24, 0))
    assert report.build(conn, BY_REGION).cells == [[0, "-"]]


@pytest.mark.parametrize("grain, names", [
    ("year", ["2024 год", "2025 год"]), ("quarter", ["I квартал 2025", "II квартал 2025"]),
    ("ytd", ["2024 год", "I квартал 2025", "I полугодие 2025", "2025 год"]), (["year", "quarter"],
     ["2024 год", "I квартал 2025", "II квартал 2025", "2025 год"])])
def test_grain(conn, put, grain, names):
    put(*[({"region": "10"}, p, 1) for p in (Y24, Y25, Q1, Q2, H1)])
    t = report.build(conn, {**BY_REGION, "columns": [{"axis": "period", "grain": grain}]})
    assert [h[0] for h in t.col_headers] == names


def test_period_limits(conn, put):
    put(({"region": "10"}, Y24, 1), ({"region": "10"}, Y25, 2), ({"region": "11"}, Y24, 3))
    t = report.build(conn, {**BY_REGION, "columns": [{"axis": "period", "from": "2025", "to": "2025"}]})
    assert (t.row_headers, t.col_headers, t.cells) == ([("Абай",)], [("2025 год",)], [[2]])


def test_undeclared_dimension_is_error(conn, put):
    put(({"region": "10", "GDP_VARIANT": "BASE"}, Y25, 1), ({"region": "10", "GDP_VARIANT": "Q_INCOME"}, Y25, 2))
    with pytest.raises(report.ReportError, match="Вариант расчёта"):
        report.build(conn, BY_REGION)
    one = {**BY_REGION, "filters": {**BY_REGION["filters"], "GDP_VARIANT": "BASE"}}
    assert report.build(conn, one).cells == [[1]]


def test_null_filter_means_without_dimension(conn, put):
    put(({"region": "10"}, Y25, 1), ({"region": "10", "OWNERSHIP": "STATE"}, Y25, 2))
    with pytest.raises(report.ReportError, match="Форма собственности"):
        report.build(conn, BY_REGION)
    assert report.build(conn, {**BY_REGION, "filters": {**BY_REGION["filters"], "OWNERSHIP": None}}).cells == [[1]]


def test_period_must_be_declared(conn, put):
    put(({"region": "10"}, Y25, 1), ({"region": "10"}, Y24, 1))
    with pytest.raises(report.ReportError, match="период"):
        report.build(conn, {**BY_REGION, "columns": [{"axis": "unit"}]})


@pytest.mark.parametrize("bad", [{"filters": {"indicator": "NOPE"}}, {"filters": {"nope": "X", "indicator": "GVA"}},
                                 {"rows": [{"axis": "nope"}]}, {"columns": [{"axis": "period", "grain": "week"}]}])
def test_bad_definition(conn, put, bad):
    put(({"region": "10"}, Y25, 1))
    with pytest.raises(report.ReportError):
        report.build(conn, {**BY_REGION, **bad})


def test_xlsx_keeps_full_number(conn, put, tmp_path):
    put(({"region": "10"}, Y25, 366.491683565948))
    report.write_xlsx(report.build(conn, BY_REGION), tmp_path / "r.xlsx", "=Название")
    ws = openpyxl.load_workbook(tmp_path / "r.xlsx").active
    assert [[c.value for c in r] for r in ws.iter_rows()] == [["=Название", None], ["Регион", "2025 год"], ["Абай", 366.491683565948]]
    assert ws["B3"].number_format == "#,##0.0" and ws["A1"].data_type == "s"


# --- настоящий файл ---

def definition(code):
    return json.loads((ROOT / "reports" / f"{code}.json").read_text(encoding="utf-8"))["definition"]


def as_dict(t):
    return {(*r, *c): v for r, line in zip(t.row_keys, t.cells) for c, v in zip(t.col_keys, line) if v is not None}


@pytest.fixture(scope="module")
def book():
    return openpyxl.load_workbook(SOURCE, data_only=True)


def test_sheet_1_restored(loaded, book):
    ws, expected, year = book.worksheets[0], {}, None
    for col in range(3, ws.max_column + 1):
        head = str(ws.cell(3, col).value)
        year = int(head[:4]) if head[:4].isdigit() else year
        for row in range(4, ws.max_row + 1):
            if (v := ws.cell(row, col).value) is not None:
                expected["".join(ws.cell(row, 2).value.split()), normalize.period(head, year)] = D(repr(v))
    assert len(expected) > 50_000
    assert as_dict(report.build(loaded, definition("bop_standard"))) == expected


def test_sheet_38_restored(loaded, book):
    ws = book.worksheets[37]
    t = report.build(loaded, definition("grp_by_activity"))
    expected, region = [], None
    for row in range(5, 674):
        if ws.cell(row, 1).value is not None:
            region = str(ws.cell(row, 1).value)
        elif ws.cell(row, 2).value:
            expected.append(((region, normalize.period(ws.cell(row, 2).value)),
                             [None if (v := ws.cell(row, c).value) is None else D(repr(v)) for c in range(3, 26)]))
    assert len(t.col_keys) == 23 and len(expected) > 600
    # порядок столбцов как на листе; пустые места и I квартал 2018 года дополнены числами листов 28, 34, 37
    built = dict(zip(t.row_keys, t.cells))
    assert [(k, [got if v is None else v for v, got in zip(line, built[k])]) for k, line in expected] == [
        (k, built[k]) for k, _ in expected]


def test_sheet_1_under_one_second(loaded):
    times = []
    for _ in range(3):
        start = time.perf_counter()
        report.build(loaded, definition("bop_standard"))
        times.append(time.perf_counter() - start)
    assert min(times) < 1.0
