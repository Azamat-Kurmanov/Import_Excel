from datetime import date

import pytest

from books import make_book
from ecc_import import reader, staging

A = ("Один", {"A1": "Заголовок", "B2": 1.5, "C2": "203 883", "D9": "-"})
B = ("Два", {"A1": "Другой", "B2": 2})
C = ("Три", {"A1": "   ", "B2": 3})


def load(conn, tmp_path, *sheets, name="f.xlsx", **kw):
    return staging.load_file(conn, make_book(tmp_path / name, *sheets), storage=tmp_path / "storage", **kw)


def sheets(conn, file_id):
    return conn.execute("""SELECT status, cells_in_file, cells_loaded, cells_blank FROM staging.import_sheet
                           WHERE file_id = %s ORDER BY sheet_no""", [file_id]).fetchall()


def total(conn, table):
    return conn.execute(f"SELECT count(*) FROM staging.{table}").fetchone()[0]


def test_load_one_and_many_sheets(conn, tmp_path):
    one = load(conn, tmp_path, A, release_date=date(2026, 3, 1))
    many = load(conn, tmp_path, A, B, C, name="g.xlsx")
    assert sheets(conn, one) == [("verified", 4, 4, 0)]
    assert sheets(conn, many) == [("verified", 4, 4, 0), ("verified", 2, 2, 0), ("verified", 1, 1, 1)]
    rows = conn.execute("SELECT status, release_date, stored_path FROM staging.import_file ORDER BY id").fetchall()
    assert rows[0][:2] == ("loaded", date(2026, 3, 1))
    assert rows[1][1] == date.today()
    assert open(rows[0][2], "rb").read() == (tmp_path / "f.xlsx").read_bytes()


def test_same_file_rejected_even_renamed(conn, tmp_path):
    first = load(conn, tmp_path, A)
    before = total(conn, "import_row")
    (tmp_path / "copy.xlsx").write_bytes((tmp_path / "f.xlsx").read_bytes())
    for name in ("f.xlsx", "copy.xlsx"):
        with pytest.raises(staging.DuplicateFile) as e:
            staging.load_file(conn, tmp_path / name, storage=tmp_path / "storage")
        assert e.value.file_id == first and e.value.created_at
    assert total(conn, "import_row") == before and total(conn, "import_file") == 1


def test_broken_file_recorded_and_can_be_retried(conn, tmp_path):
    (tmp_path / "bad.xlsx").write_text("не книга")
    for _ in range(2):
        with pytest.raises(reader.BadFile, match="не удалось прочитать"):
            staging.load_file(conn, tmp_path / "bad.xlsx", storage=tmp_path / "storage")
    rows = conn.execute("SELECT status, error FROM staging.import_file").fetchall()
    assert [r[0] for r in rows] == ["failed", "failed"] and "не удалось" in rows[0][1]


def test_roundtrip(conn, tmp_path):
    file_id = load(conn, tmp_path, A)
    sheet_id, stored = conn.execute("SELECT id, content_hash FROM staging.import_sheet").fetchone()
    s = staging.read_rows(conn, sheet_id)
    original = next(reader.read_sheets(tmp_path / "f.xlsx"))
    assert s == original and reader.content_hash(s.rows) == stored and file_id


def test_mismatch_marks_failed(conn, tmp_path, monkeypatch):
    write = staging._cells_json

    def lossy(cells):
        return write({k: v for k, v in cells.items() if k != "C"})
    monkeypatch.setattr(staging, "_cells_json", lossy)
    file_id = load(conn, tmp_path, A, B)
    assert [s[:3] for s in sheets(conn, file_id)] == [("failed", 4, 3), ("verified", 2, 2)]


def test_bad_formula_sheet_failed_others_ok(conn, tmp_path):
    file_id = load(conn, tmp_path, ("Ф", {"A1": 1, "B2": "=1+1"}), B)
    assert [s[0] for s in sheets(conn, file_id)] == ["failed", "verified"]
    assert "B2" in conn.execute("SELECT error FROM staging.import_sheet WHERE sheet_no = 1").fetchone()[0]


def test_cleanup(conn, tmp_path):
    load(conn, tmp_path, A, B, C)
    conn.execute("UPDATE staging.import_sheet SET status = 'done', processed_at = now() - interval '91 days' WHERE sheet_no = 1")
    conn.execute("UPDATE staging.import_sheet SET status = 'done', processed_at = now() - interval '89 days' WHERE sheet_no = 2")
    assert staging.cleanup(conn) == 3  # строки 1, 2 и 9 листа «Один»
    assert total(conn, "import_row") == 3 and total(conn, "import_sheet") == 3
    with pytest.raises(staging.DuplicateFile):
        staging.load_file(conn, tmp_path / "f.xlsx", storage=tmp_path / "storage")
