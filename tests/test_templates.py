"""Настоящий файл: каждое число перенесено, нашлось по смыслу и совпало с Excel."""
import csv
import json
import re
from decimal import Decimal

import openpyxl
import pytest
from openpyxl.utils import column_index_from_string, coordinate_to_tuple

from conftest import RELEASE, ROOT, SOURCE
from ecc_import import normalize, rules, staging, store

DESCRIBED_SHEETS = range(1, 93)
with open(ROOT / "tests" / "data" / "spot_checks.csv", encoding="utf-8", newline="") as f:
    SPOT_CHECKS = list(csv.DictReader(f, delimiter=";", quoting=csv.QUOTE_NONE))


def find_amounts(conn, axes):
    """Значения ряда, у которого ровно такие оси."""
    axes = dict(axes)
    start, end = axes.pop("period")
    main = [axes.pop(k, None) for k in ("indicator", "unit", "region", "activity")]
    return [r[0] for r in conn.execute("""
        SELECT o.amount FROM core.observation o JOIN core.series s ON s.id = o.series_id
        JOIN core.period p ON p.id = o.period_id JOIN core.indicator i ON i.id = s.indicator_id
        JOIN core.unit u ON u.id = s.unit_id JOIN core.region r ON r.id = s.region_id
        LEFT JOIN core.activity a ON a.id = s.activity_id
        WHERE i.code = %s AND u.code = %s AND r.kato = %s AND a.scheme || ':' || a.code IS NOT DISTINCT FROM %s
          AND p.start_date = %s AND p.end_date = %s
          AND %s = (SELECT coalesce(jsonb_object_agg(c.code, ci.code), '{}') FROM core.series_item si
                    JOIN core.classifier c ON c.id = si.classifier_id
                    JOIN core.classifier_item ci ON ci.id = si.item_id WHERE si.series_id = s.id)""",
        [*main, start, end, json.dumps(axes)])]


@pytest.mark.parametrize("row", SPOT_CHECKS, ids=lambda r: f"{r['sheet_no']}-{r['cell']}")
def test_spot(loaded, row):
    assert find_amounts(loaded, json.loads(row["axes"])) == [Decimal(row["amount"])]


@pytest.fixture(scope="module")
def book():
    return openpyxl.load_workbook(SOURCE, data_only=True)


@pytest.fixture(scope="module")
def lookup(loaded):
    return store.DbLookup(loaded)


@pytest.mark.parametrize("sheet_no", DESCRIBED_SHEETS)
def test_sheet_complete(loaded, book, lookup, sheet_no):
    sheet_id, status, error, sheet_rules, result = loaded.execute("""
        SELECT s.id, s.status, s.error, t.rules, s.result FROM staging.import_sheet s
        LEFT JOIN core.sheet_template t ON t.id = s.template_id WHERE s.sheet_no = %s""", [sheet_no]).fetchone()
    assert (status, error) == ("done", None)
    in_file = {}
    for row in book.worksheets[sheet_no - 1].iter_rows():
        for c in row:
            if c.value is not None and str(c.value).strip():
                v = normalize.value(Decimal(repr(c.value)) if isinstance(c.value, (int, float)) else c.value)
                if v:
                    in_file[c.coordinate] = v
    parsed = rules.parse(staging.read_rows(loaded, sheet_id), sheet_rules, lookup, RELEASE)
    taken = {c.ref: (c.amount, c.mark) for c in parsed.cells}
    assert taken == {ref: in_file[ref] for ref in taken}
    assert len(taken) == sum(v for k, v in result.items() if k != "notes")

    stored = {r[0]: (r[1], r[2]) for r in loaded.execute(
        "SELECT cell_ref, amount, mark FROM core.observation WHERE sheet_id = %s", [sheet_id])}
    assert stored == {ref: taken[ref] for ref in stored}

    # числа, которые не перенесены, должны быть только в шапках, кодах и столбцах пояснений
    blocks = sheet_rules["blocks"]
    first_col = min(column_index_from_string(b["first_col"]) for b in blocks)
    note_cols = {b["notes"][k] for b in blocks if "notes" in b for k in ("amount_col", "text_col")}
    data_rows = {coordinate_to_tuple(ref)[0] for ref in taken}
    lost = [ref for ref in in_file.keys() - taken.keys()
            if (p := coordinate_to_tuple(ref))[0] in data_rows and p[1] >= first_col
            and re.match("[A-Z]+", ref)[0] not in note_cols]
    assert lost == []
    for ref in in_file.keys() - taken.keys():
        row, col = coordinate_to_tuple(ref)
        if row not in data_rows and col >= first_col:
            text = str(in_file[ref][0])
            assert normalize.period(text, 2000) or in_file[ref][0] < 100, f"{ref}: число {text} не перенесено"


def test_bop_conflicts(loaded):
    found = dict(loaded.execute("""
        SELECT s.sheet_no, count(*) FROM core.import_issue i JOIN staging.import_sheet s ON s.id = i.sheet_id
        JOIN staging.import_sheet o ON o.id = (i.details->>'лист в базе')::bigint
             OR (o.file_id = s.file_id AND o.sheet_name = i.details->>'другой лист')
        WHERE i.kind = 'conflict' AND o.sheet_no = 1 GROUP BY 1""").fetchall())
    assert found == {2: 3, 3: 23}
