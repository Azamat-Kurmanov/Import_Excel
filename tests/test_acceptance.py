"""Раздел 12 проекта на настоящем файле. Остальные его пункты: test_templates.py, test_report.py, test_worker.py."""
from datetime import date
from decimal import Decimal

import openpyxl
import pytest

from conftest import ROOT, SOURCE
from ecc_import import db, errors, staging, worker

COLUMNS = """SELECT table_schema, table_name, column_name, data_type FROM information_schema.columns
             WHERE table_schema IN ('core', 'staging') ORDER BY 1, 2, 3"""


def test_all_sheets_done(loaded):
    rows = loaded.execute("SELECT sheet_no, status, cells_in_file = cells_loaded FROM staging.import_sheet ORDER BY 1").fetchall()
    assert rows == [(n, "done", True) for n in range(1, 93)]


def test_same_file_rejected(loaded, tmp_path):
    with pytest.raises(staging.DuplicateFile):
        staging.load_file(loaded, SOURCE, storage=tmp_path)
    assert loaded.execute("SELECT count(*) FROM staging.import_file").fetchone() == (1,)


def test_sheet_without_date_uses_release_year(conn, tmp_path):
    """Лист 67 даты не содержит: файл следующего года не заменяет прежние числа."""
    db.load_templates(conn, ROOT / "templates")
    book = openpyxl.load_workbook(SOURCE, data_only=True)
    sheet = book.worksheets[66]
    for ws in book.worksheets:
        if ws is not sheet:
            book.remove(ws)
    for year in (2026, 2027):
        sheet["C4"] = year / 100
        book.save(path := tmp_path / f"{year}.xlsx")
        staging.load_file(conn, path, date(year, 5, 20), tmp_path / "storage")
        worker.run(conn, once=True)
    assert conn.execute("""SELECT p.start_date, p.end_date, count(*) FROM core.observation o
                           JOIN core.period p ON p.id = o.period_id GROUP BY 1, 2 ORDER BY 1""").fetchall() == [
        (date(y, 1, 1), date(y, 1, 1), 16) for y in (2026, 2027)]
    assert conn.execute("SELECT count(*) FROM core.observation_history").fetchone() == (0,)


def test_next_publications(conn, tmp_path):
    """Лист 92 приходит трижды: впервые, без изменений в другом файле, с исправленным числом и новым месяцем."""
    db.load_templates(conn, ROOT / "templates")
    book = openpyxl.load_workbook(SOURCE, data_only=True)
    sheet = book.worksheets[91]
    for ws in book.worksheets[:91]:
        book.remove(ws)

    def publish(day):
        book.properties.title = str(day)  # другой файл с тем же листом
        path = tmp_path / f"{day}.xlsx"
        book.save(path)
        file_id = staging.load_file(conn, path, day, tmp_path / "storage")
        worker.run(conn, once=True)
        return conn.execute("SELECT status, result FROM staging.import_sheet WHERE file_id = %s", [file_id]).fetchone()

    assert publish(date(2026, 3, 1))[0] == "done"
    columns = conn.execute(COLUMNS).fetchall()
    assert publish(date(2026, 4, 1)) == ("duplicate", None)

    assert sheet["E4"].value == 33.7
    sheet["E4"] = 33.9
    sheet["F3"], sheet["F4"], sheet["F5"] = "январь-март 2026 года", 34.1, 7.3
    status, result = publish(date(2026, 5, 1))
    assert status == "done" and (result["inserted"], result["updated"], result["unchanged"]) == (2, 1, 5)
    assert conn.execute("""SELECT o.amount, h.amount FROM core.observation o JOIN core.observation_history h
                           ON (h.series_id, h.period_id) = (o.series_id, o.period_id)""").fetchall() == [
        (Decimal("33.9"), Decimal("33.7"))]
    assert conn.execute(COLUMNS).fetchall() == columns


def test_verify_finds_the_same_errors_as_import(loaded):
    sql = """SELECT sheet_id, cell_ref, kind FROM core.import_issue ORDER BY 1, 2, 3"""
    before = loaded.execute(sql).fetchall()
    r = errors.check(loaded)
    assert len(before) == 270 and loaded.execute(sql).fetchall() == before
    assert (len(r.fixed), len(r.left), len(r.new), len(r.unchecked)) == (0, 270, 0, 0)
    texts = {(e.sheet_no, e.ref): e.description for e in r.left}
    assert all("Показатель: " in t and "период: " in t and "должны совпадать" in t for t in texts.values())
    assert "BFPAECB_BP6_USD" in texts[3, "AB33"] and "названы по-разному" in texts[3, "AB33"]
    assert "названы по-разному" not in texts[3, "C15"]
