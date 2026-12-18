import pytest

from test_worker import gva, load, template, work  # noqa: F401  load нужен как фикстура
from ecc_import import db, errors, worker

TITLE2 = "Стоимость из другой таблицы"


@pytest.fixture
def two(conn, load, tmp_path):  # noqa: F811
    """Два листа об одном показателе, главнее первый."""
    template(tmp_path / "t", "other", TITLE2, priority=200)
    db.load_templates(conn, tmp_path / "t")

    def run(a, b, **kw):
        return load(gva(a, name="Первый"), gva(b, name="Второй", title=TITLE2), **kw)
    return run


def table(conn):
    return conn.execute("""SELECT s.file_id, s.sheet_name, i.cell_ref, i.kind FROM core.import_issue i
                           JOIN staging.import_sheet s ON s.id = i.sheet_id ORDER BY i.id""").fetchall()


def sizes(r):
    return len(r.fixed), len(r.left), len(r.new), len(r.unchecked)


def test_verify_before_work_writes_only_errors(conn, two):
    two(1, 2)
    r = errors.check(conn)
    assert sizes(r) == (0, 0, 1, 0) and table(conn) == [(1, "Второй", "B3", "conflict")]
    d = r.new[0].details
    assert (d["на листе"], d["другой лист"], d["ячейка другого листа"], d["на другом листе"]) == ("2", "Первый", "B3", "1")
    for t in ("observation", "series", "period"):
        assert conn.execute(f"SELECT count(*) FROM core.{t}").fetchone()[0] == 0


def test_same_result_after_work(conn, two):
    two(1, 2)
    seen = []
    worker.run(conn, once=True, checked=seen.append)
    assert sizes(seen[0]) == (0, 0, 1, 0)
    assert sizes(errors.check(conn)) == (0, 1, 0, 0) and len(table(conn)) == 1


@pytest.mark.parametrize("a, b", [(1, 1), (2, 2)])  # исправлен второй лист или первый, другой лист не менялся
def test_fixed_error_is_erased(conn, two, a, b):
    two(1, 2)
    work(conn)
    two(a, b)
    assert sizes(errors.check(conn)) == (1, 0, 0, 0) and table(conn) == []
    work(conn)
    assert sizes(errors.check(conn)) == (0, 0, 0, 0)
    assert conn.execute("SELECT amount FROM core.observation ORDER BY period_id LIMIT 1").fetchone()[0] == a


def test_new_error_in_unchanged_sheet(conn, two):
    """Второй лист не менялся и считается повтором, но первый теперь ему противоречит."""
    two(1, 1)
    work(conn)
    two(5, 1)
    seen = []
    worker.run(conn, once=True, checked=seen.append)
    assert sizes(seen[0]) == (0, 0, 1, 0) and table(conn) == [(2, "Второй", "B3", "conflict")]


def test_still_wrong_after_edit(conn, two):
    two(1, 2)
    errors.check(conn)
    two(1, 3)
    r = errors.check(conn)
    assert sizes(r) == (0, 1, 0, 0) and r.left[0].details["на листе"] == "3" and table(conn)[0][0] == 2


def test_unreadable_sheet_does_not_hide_old_error(conn, two):
    two(1, 2)
    errors.check(conn)
    two("примерно 5", 2)
    r = errors.check(conn)
    assert sizes(r) == (0, 0, 1, 1) and r.new[0].ref == "B3" and r.new[0].kind == "bad_value"
    assert len(table(conn)) == 2
    two(2, 2)
    assert sizes(errors.check(conn)) == (2, 0, 0, 0) and table(conn) == []


def test_missing_sheet_does_not_hide_old_error(conn, two, load):  # noqa: F811
    two(1, 2)
    errors.check(conn)
    load(gva(1, name="Первый"))
    assert sizes(errors.check(conn)) == (0, 0, 0, 1) and len(table(conn)) == 1


def test_whole_sheet_errors(conn, load):  # noqa: F811
    name, cells = gva()
    load(("Новый", {"A1": "Неизвестная форма", "B2": 1}), (name, {**cells, "A4": "Абай", "B4": 7}))
    r = errors.check(conn)
    assert [(e.sheet, e.ref) for e in r.new] == [("Новый", None), (name, None)]
    assert "нет описания" in r.new[0].details["текст"] and "B3 и B4" in r.new[1].details["текст"]


def test_no_files(conn):
    with pytest.raises(ValueError, match="Нет загруженных"):
        errors.check(conn)
    with pytest.raises(ValueError, match="Файл 7 не найден"):
        errors.check(conn, 7)


def described(conn):
    return [r[0] for r in conn.execute("SELECT description FROM core.import_issue ORDER BY id")]


def test_conflict_description(conn, two):
    two(4, 5)
    errors.check(conn)
    text, = described(conn)
    for part in ("Показатель: Валовая добавленная стоимость", "регион: Абай", "период: 2024 год", "единица: млн тенге",
                 "«Второй», ячейка B3: 5", "«Первый», ячейка B3: 4", "Разница 1 (25 %)", "должны совпадать",
                 "берётся число листа «Первый»"):
        assert part in text, f"{part} нет в: {text}"


def test_every_kind_is_described(conn, load, two):  # noqa: F811
    load(gva(region="Арка"), gva("примерно 5"), ("Новый", {"A1": "Неизвестная форма", "B2": 1}))
    errors.check(conn)
    label, value, sheet = described(conn)
    assert "Неизвестная подпись: Арка" in label and "не переносится" in label
    assert "Значение не читается: примерно 5" in value
    assert "нет описания структуры листа" in sheet


def test_outdated_is_described(conn, load):  # noqa: F811
    load(gva(1), day=20)
    work(conn)
    load(gva(2), day=10)
    work(conn)
    text, = described(conn)
    assert "Число не записано" in text and "регион: Абай" in text and "20.01.2026" in text


def test_old_table_gets_description_column(conn, two):
    conn.execute("ALTER TABLE core.import_issue DROP COLUMN description")
    db.init_schema(conn)
    two(1, 2)
    errors.check(conn)
    assert described(conn)[0]
