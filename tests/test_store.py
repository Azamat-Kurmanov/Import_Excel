from datetime import date
from decimal import Decimal as D

import pytest

from ecc_import import store
from ecc_import.rules import Cell, Note, Parsed

Y20, Y21 = (date(2020, 1, 1), date(2020, 12, 31)), (date(2021, 1, 1), date(2021, 12, 31))
JAN, FEB, MAR = date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 1)


def cell(v, period=Y20, ref="C5", **axes):
    amount, mark = (None, v) if isinstance(v, str) else (D(str(v)), None)
    return Cell(ref, {"source": "BNS", "indicator": "GVA", "unit": "KZT_MLN", "region": "35",
                      "activity": "OKED:F", "period": period, **axes}, amount, mark)


@pytest.fixture
def sheet(conn):
    """Создаёт лист нового файла: sheet(дата публикации, описание, приоритет)"""
    def make(release=JAN, template="a", priority=100, no=1):
        tid = conn.execute("""INSERT INTO core.sheet_template (code, source_id, signature, rules, priority)
                              VALUES (%s, 1, '{}', '{}', %s)
                              ON CONFLICT (code) DO UPDATE SET priority = excluded.priority RETURNING id""",
                           [template, priority]).fetchone()[0]
        fid = conn.execute("""INSERT INTO staging.import_file (file_name, file_hash, stored_path, release_date, status)
                              VALUES ('f', md5(random()::text), '', %s, 'loaded') RETURNING id""", [release]).fetchone()[0]
        return conn.execute("""INSERT INTO staging.import_sheet (file_id, sheet_no, sheet_name, template_id, status)
                               VALUES (%s, %s, 's', %s, 'queued') RETURNING id""", [fid, no, tid]).fetchone()[0]
    return make


def save(conn, sheet_id, *cells, **kw):
    r = store.save(conn, sheet_id, Parsed(cells=list(cells), **kw))
    assert sum(v for k, v in r.items() if k != "notes") == len(cells)
    return {k: v for k, v in r.items() if v}


def current(conn):
    return conn.execute("SELECT amount, mark, release_date, sheet_id FROM core.observation ORDER BY series_id, period_id").fetchall()


def count(conn, table):
    return conn.execute(f"SELECT count(*) FROM core.{table}").fetchone()[0]


def issues(conn):
    return [r[0] for r in conn.execute("SELECT kind FROM core.import_issue ORDER BY id")]


def test_insert_then_unchanged(conn, sheet):
    cells = cell(1), cell(2, Y21)
    assert save(conn, sheet(), *cells) == {"inserted": 2}
    assert save(conn, sheet(), *cells) == {"unchanged": 2}
    assert (count(conn, "series"), count(conn, "observation"), count(conn, "period")) == (1, 2, 2)


def test_dimensions_make_different_series(conn, sheet):
    assert save(conn, sheet(), cell(1), cell(2, OWNERSHIP="STATE"), cell(3, OWNERSHIP="PRIVATE", GDP_VARIANT="BASE"),
                cell(4, activity="OKED:G")) == {"inserted": 4}
    assert (count(conn, "series"), count(conn, "series_item")) == (4, 3)


def test_number_kept_exactly(conn, sheet):
    save(conn, sheet(), Cell("C5", cell(1).axes, D("366.491683565948"), None))
    assert str(current(conn)[0][0]) == "366.491683565948"


def test_newer_release_updates_and_keeps_history(conn, sheet):
    first, second = sheet(JAN), sheet(FEB)
    save(conn, first, cell(1))
    assert save(conn, second, cell(2)) == {"updated": 1}
    assert current(conn) == [(D(2), None, FEB, second)]
    assert conn.execute("SELECT amount, release_date, sheet_id FROM core.observation_history").fetchall() == [(D(1), JAN, first)]


def test_older_release_is_outdated(conn, sheet):
    save(conn, sheet(FEB), cell(2))
    assert save(conn, sheet(JAN), cell(1)) == {"outdated": 1}
    assert current(conn)[0][0] == 2 and issues(conn) == ["outdated"]


def test_confirmed_value_survives_late_intermediate_release(conn, sheet):
    save(conn, sheet(JAN), cell(1))
    assert save(conn, sheet(MAR), cell(1)) == {"unchanged": 1}
    assert save(conn, sheet(FEB), cell(9)) == {"outdated": 1}
    assert current(conn)[0][0] == 1


def test_same_date_same_template_newer_file_updates(conn, sheet):
    save(conn, sheet(), cell(1))
    assert save(conn, sheet(), cell(2)) == {"updated": 1}


def test_requeued_older_file_same_date_is_outdated(conn, sheet):
    old, new = sheet(), sheet()
    save(conn, new, cell(2))
    assert save(conn, old, cell(1)) == {"outdated": 1}


def test_requeued_same_sheet_fixes_itself(conn, sheet):
    s = sheet()
    save(conn, s, cell(1))
    assert save(conn, s, cell(2)) == {"updated": 1}


@pytest.mark.parametrize("main_first", [True, False])
def test_conflict_lower_priority_number_wins(conn, sheet, main_first):
    main, other = (sheet(template="main", priority=10), cell(1)), (sheet(template="other", priority=20), cell(2))
    first, second = (main, other) if main_first else (other, main)
    save(conn, *first)
    assert save(conn, *second) == {"conflict": 1}
    assert current(conn)[0][0] == 1 and issues(conn) == ["conflict"]
    assert count(conn, "observation_history") == (0 if main_first else 1)


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_equal_priority_does_not_depend_on_order(conn, sheet, order):
    """Лист 1 мог ждать псевдонима и перенестись после листа 2."""
    for no in order:
        save(conn, sheet(template=f"t{no}", no=no), cell(no))
    assert current(conn)[0][0] == 1 and issues(conn) == ["conflict"]


def test_requeue_after_fixed_rules_removes_wrong_keys(conn, sheet):
    s = sheet()
    save(conn, s, cell(1), cell(2, region="10"))
    save(conn, sheet(template="b"), cell(7, region="11"))
    assert save(conn, s, cell(1), cell(2, region="15")) == {"inserted": 1, "unchanged": 1}
    assert [r[0] for r in conn.execute("""SELECT r.kato FROM core.observation o JOIN core.series s ON s.id = o.series_id
                                          JOIN core.region r ON r.id = s.region_id ORDER BY 1""")] == ["11", "15", "35"]
    assert count(conn, "observation_history") == 1


def test_rounding_between_sheets_is_not_conflict(conn, sheet):
    save(conn, sheet(template="a"), cell(16788344.64648524))
    assert save(conn, sheet(template="b"), cell(16788344.5464853)) == {"unchanged": 1}


def test_small_change_in_new_release_is_update(conn, sheet):
    save(conn, sheet(JAN), cell(100000000.0))
    assert save(conn, sheet(FEB), cell(100000000.5)) == {"updated": 1}


def test_number_to_dash(conn, sheet):
    save(conn, sheet(JAN), cell(5))
    assert save(conn, sheet(FEB), cell("-")) == {"updated": 1}
    assert current(conn)[0][:2] == (None, "-")


def test_duplicate_key_in_sheet(conn, sheet):
    assert save(conn, sheet(), cell(1), cell(1, ref="D5")) == {"inserted": 1, "unchanged": 1}
    with pytest.raises(store.SheetError, match="C9.*D9|D9.*C9"):
        save(conn, sheet(), cell(1, ref="C9"), cell(2, ref="D9"))


def test_missing_value_not_deleted(conn, sheet):
    save(conn, sheet(JAN), cell(1), cell(2, Y21))
    save(conn, sheet(FEB), cell(2, Y21))
    assert count(conn, "observation") == 2


def test_missing_axis_is_error(conn, sheet):
    with pytest.raises(store.SheetError, match="C5.*region"):
        save(conn, sheet(), cell(1, region=None))


def test_unknown_code_is_error(conn, sheet):
    with pytest.raises(store.SheetError, match="NOPE"):
        save(conn, sheet(), cell(1, OWNERSHIP="NOPE"))


def test_budget_items_created_with_parents(conn, sheet):
    items = [("BUDGET_ITEM", "II", "II. ЗАТРАТЫ"), ("BUDGET_ITEM", "II/07", "ЖКХ"), ("BUDGET_ITEM", "II/07/2/512", "Отдел")]
    save(conn, sheet(), cell(1, BUDGET_ITEM="II/07/2/512"), new_items=items)
    save(conn, sheet(), cell(1, BUDGET_ITEM="II/07/2/512"), new_items=items)
    assert conn.execute("""SELECT i.code, i.name, p.code FROM core.classifier_item i LEFT JOIN core.classifier_item p
                           ON p.id = i.parent_id WHERE i.code LIKE 'II%' ORDER BY 1""").fetchall() == [
        ("II", "II. ЗАТРАТЫ", None), ("II/07", "ЖКХ", "II"), ("II/07/2/512", "Отдел", "II/07")]


def test_new_item_forbidden_for_manual_classifier(conn, sheet):
    with pytest.raises(store.SheetError, match="OWNERSHIP"):
        save(conn, sheet(), cell(1), new_items=[("OWNERSHIP", "X", "x")])


def test_notes_replaced_not_duplicated(conn, sheet):
    def notes(*texts):
        return [Note("T5", cell(1).axes, D(3), t) for t in texts]
    s = sheet()
    assert save(conn, s, cell(1), notes=notes("а", None)) == {"inserted": 1, "notes": 2}
    save(conn, s, cell(1), notes=notes("а", "б"))
    assert conn.execute("SELECT line_no, note FROM core.observation_note ORDER BY 1").fetchall() == [(1, "а"), (2, "б")]
    with pytest.raises(store.SheetError, match="T5"):
        save(conn, s, cell(1, Y21), notes=notes("а"))


def test_new_file_with_same_number_replaces_notes(conn, sheet):
    for text in ("старая", "новая"):
        save(conn, sheet(), cell(1), notes=[Note("T5", cell(1).axes, None, text)])
    assert conn.execute("SELECT note FROM core.observation_note").fetchall() == [("новая",)]


def test_period_names(conn, sheet):
    spans = {"2020 год": Y20, "II квартал 2025": (date(2025, 4, 1), date(2025, 6, 30)),
             "I полугодие 2025": (date(2025, 1, 1), date(2025, 6, 30)), "март 2026": (date(2026, 3, 1), date(2026, 3, 31)),
             "9 месяцев 2025": (date(2025, 1, 1), date(2025, 9, 30)), "на 1 марта 2026": (date(2026, 3, 1), date(2026, 3, 1)),
             "январь-апрель 2024": (date(2024, 1, 1), date(2024, 4, 30))}
    for name, span in spans.items():
        assert store.period_name(*span) == name


@pytest.mark.parametrize("alias, kato", [
    ("Жетысу", "33"), ("Область Жетісу", "33"), ("Жетысуская область", "33"), ("Улытауская область", "62"),
    ("Абайская область", "10"), ("г. Нур-Султан", "71"), ("город Астана", "71"), ("г.Астана1)", "71"),
    ("Южно-Казахстанская", "51"), ("Туркестанская область", "61"), ("Республика Казахстан", "0"), ("Марс", None)])
def test_region_alias(conn, alias, kato):
    assert store.DbLookup(conn).find("region", alias) == kato


def test_lookup_by_code_and_scheme(conn):
    find = store.DbLookup(conn).find
    assert find("region", D(35), "code") == "35" and find("region", "350000000") == "35"
    assert find("activity", "Промышленность") == "AGG:INDUSTRY"
    assert find("activity", "Промышленность", scheme=["OKED"]) is None
    assert find("activity", "Строительство") == "OKED:F"
    assert find("activity", "Образование") == "OKED:P"  # раздел 85 с тем же именем вложен в секцию
    assert find("activity", "05", "code") == "OKED:05"
    assert find("BOP_ITEM", " BCA_ BP6_USD ", "code") == "BCA_BP6_USD"
    assert find("LOAN_TERM", " краткосрочные") == "SHORT"


def test_labels_are_unambiguous(conn):
    """Одно написание не должно указывать на две записи. Статьи ПБ и бюджета ищутся только по коду."""
    assert store.DbLookup(conn).ambiguous == {}
