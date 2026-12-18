import json
from datetime import date

import pytest

from books import make_book
from ecc_import import db, staging, worker

RULES = {"constants": {"source": "BNS", "indicator": "GVA", "unit": "KZT_MLN"},
         "blocks": [{"header_rows": [2], "first_row": 3, "first_col": "B", "cols": [{"axis": "period", "rows": [2]}],
                     "rows": [{"axis": "region", "col": "A"}]}]}


def template(folder, code="gva", title="Валовая стоимость", **kw):
    folder.mkdir(exist_ok=True)
    (folder / f"{code}.json").write_text(json.dumps(
        {"code": code, "source": "BNS", "signature": {"all": [title]}, "rules": RULES, **kw}, ensure_ascii=False))


def gva(v=1, name="ВДС", title="Валовая стоимость", region="Абай"):
    return name, {"A1": title, "B2": 2024, "C2": 2025, "A3": region, "B3": v, "C3": 10}


@pytest.fixture
def load(conn, tmp_path):
    template(tmp_path / "t")
    db.load_templates(conn, tmp_path / "t")
    files = iter(range(100))

    def run(*sheets, day=1):
        return staging.load_file(conn, make_book(tmp_path / f"{next(files)}.xlsx", *sheets), date(2026, 1, day), tmp_path / "s")
    return run


def work(conn):
    worker.run(conn, once=True)


def statuses(conn):
    return [r[0] for r in conn.execute("SELECT status FROM staging.import_sheet ORDER BY id")]


def amounts(conn):
    return [int(r[0]) for r in conn.execute("SELECT amount FROM core.observation ORDER BY series_id, period_id")]


def test_happy_path(conn, load):
    load(gva())
    worker.route(conn)
    assert statuses(conn) == ["queued"]
    work(conn)
    assert statuses(conn) == ["done"] and amounts(conn) == [1, 10]
    result, processed = conn.execute("SELECT result, processed_at FROM staging.import_sheet").fetchone()
    assert result["inserted"] == 2 and processed


def test_known_sheet_in_other_file_is_duplicate(conn, load):
    load(gva(), gva(5, name="ВДС 2", region="Акмолинская"))
    work(conn)
    load(gva(name="Другое имя"), gva(6, name="ВДС 2", region="Акмолинская"))
    work(conn)
    assert statuses(conn) == ["done", "done", "duplicate", "done"]
    assert conn.execute("SELECT duplicate_of_id FROM staging.import_sheet ORDER BY id LIMIT 1 OFFSET 2").fetchone() == (1,)
    assert amounts(conn) == [1, 10, 6, 10]


def test_returned_old_numbers_are_not_duplicate(conn, load):
    for day, v in ((1, 1), (2, 2), (3, 1)):
        load(gva(v), day=day)
        work(conn)
    assert statuses(conn) == ["done"] * 3 and amounts(conn) == [1, 10]


def test_returned_old_numbers_in_one_queue(conn, load):
    """Три файла одного дня, второй и третий загружены до обработки: верны числа последнего."""
    load(gva(1))
    work(conn)
    load(gva(2))
    load(gva(1))
    work(conn)
    assert amounts(conn) == [1, 10]


def test_duplicate_confirms_release_date(conn, load):
    load(gva(1), day=1)
    work(conn)
    load(gva(1), ("Прочее", {"A1": 1}), day=20)
    work(conn)
    load(gva(9), day=10)
    work(conn)
    assert statuses(conn)[1] == "duplicate" and amounts(conn) == [1, 10]


def test_unknown_sheet_waits_others_done(conn, load, tmp_path):
    load(("Новый", {"A1": "Что-то новое", "B2": 1}), gva())
    work(conn)
    assert statuses(conn) == ["needs_template", "done"]
    assert "описани" in conn.execute("SELECT error FROM staging.import_sheet ORDER BY id LIMIT 1").fetchone()[0]


def test_template_added_later(conn, load, tmp_path):
    load(gva(title="Новая форма"))
    work(conn)
    template(tmp_path / "t", "new", "Новая форма")
    db.load_templates(conn, tmp_path / "t")
    work(conn)
    assert statuses(conn) == ["done"]


def test_two_templates_fit(conn, load, tmp_path):
    template(tmp_path / "t", "second", "стоимость")
    db.load_templates(conn, tmp_path / "t")
    load(gva())
    work(conn)
    assert statuses(conn) == ["needs_template"]
    assert "gva, second" in conn.execute("SELECT error FROM staging.import_sheet").fetchone()[0]


def test_unknown_label_then_alias_then_requeue(conn, load):
    load(gva(region="Арка"))
    work(conn)
    assert statuses(conn) == ["needs_mapping"] and amounts(conn) == []
    assert conn.execute("SELECT cell_ref, kind, details FROM core.import_issue").fetchall() == [
        ("A3", "unknown_label", {"текст": "Арка"})]
    conn.execute("UPDATE core.region SET aliases = '{Арка}' WHERE kato = '35'")
    worker.requeue(conn, 1)
    work(conn)
    assert statuses(conn) == ["done"] and amounts(conn) == [1, 10]
    assert conn.execute("SELECT count(*) FROM core.import_issue").fetchone()[0] == 0


def test_bad_value_fails_sheet(conn, load):
    load(gva("примерно 5"), gva(3, region="Акмолинская"))
    work(conn)
    assert statuses(conn) == ["failed", "done"] and amounts(conn) == [3, 10]
    assert "B3" in conn.execute("SELECT error FROM staging.import_sheet ORDER BY id LIMIT 1").fetchone()[0]


def test_error_rolls_back_and_marks_failed(conn, load):
    name, cells = gva()
    load((name, {**cells, "A4": "Акмолинская", "B4": 4, "A5": "Абай", "B5": 7}))
    work(conn)
    assert statuses(conn) == ["failed"] and amounts(conn) == []
    assert "B3 и B5" in conn.execute("SELECT error FROM staging.import_sheet").fetchone()[0]
    assert conn.execute("SELECT count(*) FROM core.series").fetchone()[0] == 0


def test_requeue_refused(conn, load):
    load(gva())
    work(conn)
    with pytest.raises(ValueError, match="не найден"):
        worker.requeue(conn, 999)
    conn.execute("DELETE FROM staging.import_row")
    with pytest.raises(ValueError, match="строки уже удалены"):
        worker.requeue(conn, 1)


def test_two_workers_take_different_sheets(conn, load, tmp_db_url):
    load(gva(), gva(5, region="Акмолинская"))
    worker.route(conn)
    with db.connect(tmp_db_url) as other:
        first = other.execute(worker.NEXT_SQL).fetchone()[0]
        assert worker.process_next(conn) not in (None, first)
        assert worker.process_next(conn) is None
        other.rollback()
    assert worker.process_next(conn) == first
