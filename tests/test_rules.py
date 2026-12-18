from datetime import date
from decimal import Decimal as D

import pytest
from openpyxl.utils import coordinate_to_tuple, get_column_letter

from ecc_import import normalize, rules
from ecc_import.reader import SheetData

NAMES = {
    "region": {"абай": "10", "акмолинская": "11", "10": "10", "11": "11"},
    "activity": {"промышленность": "AGG:INDUSTRY", "строительство": "OKED:F"},
    "LOAN_TERM": {"краткосрочные": "SHORT", "долгосрочные": "LONG"},
    "CURRENCY": {"в национальной валюте": "NATIONAL"},
}


class Lookup:
    def find(self, axis, text, by="label", scheme=None):
        return NAMES.get(axis, {}).get(normalize.label(text))


def sheet(cells, merged=()):
    s = SheetData(1, "Лист", merged=list(merged))
    for ref, v in cells.items():
        r, c = coordinate_to_tuple(ref)
        s.rows.setdefault(r, {})[get_column_letter(c)] = D(str(v)) if isinstance(v, (int, float)) else v
    return s


def parse(data, block, merged=(), **top):
    return rules.parse(sheet(data, merged), {"constants": {"unit": "U"}, **top, "blocks": [block]}, Lookup())


def got(p):
    """{адрес: оси без констант}; проблем быть не должно"""
    assert p.problems == []
    return {c.ref: {k: v for k, v in c.axes.items() if k != "unit"} for c in p.cells}


def year(y):
    return date(y, 1, 1), date(y, 12, 31)


def kinds(p):
    return [(x.ref, x.kind) for x in p.problems]


ROWS = {"header_rows": [1], "first_row": 2, "first_col": "C", "cols": [{"axis": "period", "rows": [1]}],
        "rows": [{"axis": "region", "col": "A", "by": "code"}, {"axis": "region", "col": "B"}]}


def test_constants_and_values():
    p = parse({"C1": 2020, "A2": "10", "B2": "Абай", "C2": "1 500,5", "D1": "2021 год 2)", "D2": "-"}, ROWS)
    assert [(c.ref, c.amount, c.mark) for c in p.cells] == [("C2", D("1500.5"), None), ("D2", None, "-")]
    assert p.cells[0].axes == {"unit": "U", "region": "10", "period": year(2020)}
    assert p.cells[1].axes["period"] == year(2021)


def test_period_in_merged_two_row_header():
    block = {**ROWS, "header_rows": [1, 2], "first_row": 3, "cols": [{"axis": "period", "rows": [1, 2]}]}
    a = got(parse({"C1": 2000, "C2": "I", "D2": "II", "A3": "10", "C3": 1, "D3": 2}, block, merged=["C1:D1"]))
    assert a["D3"]["period"] == (date(2000, 4, 1), date(2000, 6, 30))


def test_empty_header_is_not_inherited_unless_asked():
    cells = {"C1": 2000, "C2": "I", "D2": "II", "A3": "10", "C3": 1, "D3": 2}
    block = {**ROWS, "header_rows": [1, 2], "first_row": 3, "cols": [{"axis": "period", "rows": [1, 2]}]}
    assert kinds(parse(cells, block)) == [("D1", "bad_period")]
    assert len(got(parse(cells, {**block, "fill_right": [1]}))) == 2


def test_carry_year_in_one_row():
    block = {**ROWS, "cols": [{"axis": "period", "rows": [1], "carry_year": True}]}
    a = got(parse({"C1": 2000, "D1": "1 квартал", "E1": 2001, "F1": "1 квартал",
                   "A2": "10", "C2": 1, "D2": 2, "E2": 3, "F2": 4}, block))
    assert [a[r]["period"][0] for r in ("C2", "D2", "E2", "F2")] == [
        date(2000, 1, 1), date(2000, 1, 1), date(2001, 1, 1), date(2001, 1, 1)]
    assert a["F2"]["period"][1] == date(2001, 3, 31)


def test_region_carried_down_period_in_rows():
    block = {"header_rows": [1], "first_row": 2, "first_col": "C", "cols": [{"axis": "activity", "rows": [1]}],
             "rows": [{"axis": "region", "col": "A", "by": "code", "carry": True},
                      {"axis": "region", "col": "B", "carry": True}, {"axis": "period", "col": "B"}]}
    a = got(parse({"C1": "Строительство", "A2": "10", "B2": "Абай", "B3": "2020 год", "C3": 1,
                   "A4": "11", "B5": "2020 год", "C5": 2}, block))
    assert a == {"C3": {"activity": "OKED:F", "region": "10", "period": year(2020)},
                 "C5": {"activity": "OKED:F", "region": "11", "period": year(2020)}}


def test_code_and_name_disagree():
    assert kinds(parse({"C1": 2020, "A2": "10", "B2": "Акмолинская", "C2": 1}, ROWS)) == [("B2", "unknown_label")]


STICKY = {"header_rows": [1], "first_row": 2, "first_col": "B", "cols": [{"axis": "period", "rows": [1]}], "mode": "sticky",
          "ignore": "в том числе.*",
          "rows": [{"axis": "LOAN_TERM", "col": "A", "carry": True}],
          "labels": {"малого": {"BORROWER": "SMALL", "LOAN_TERM": None},
                     "среднего": {"BORROWER": "MEDIUM", "LOAN_TERM": None}}}


def test_sticky_labels():
    a = got(parse({"B1": 2020, "A2": "Малого", "B2": 1, "A3": "в том числе:", "A4": " краткосрочные", "B4": 2,
                   "A5": "Среднего", "B5": 3}, STICKY))
    y = {"period": year(2020)}
    assert a == {"B2": {"BORROWER": "SMALL", **y}, "B4": {"BORROWER": "SMALL", "LOAN_TERM": "SHORT", **y},
                 "B5": {"BORROWER": "MEDIUM", **y}}


def test_row_labels_not_sticky():
    block = {**ROWS, "labels": {"Всего": {"region": "0"}}, "rows": [{"axis": "region", "col": "B"}]}
    a = got(parse({"C1": 2020, "B2": "Всего", "C2": 1, "B3": "Абай", "C3": 2}, block))
    assert [a[r]["region"] for r in ("C2", "C3")] == ["0", "10"]


def test_repeated_blocks():
    block = {"start": {"col": "A", "regex": r"20\d\d год"}, "header_rows": [2], "first_row": 3, "first_col": "B",
             "cells": [{"axis": "period", "cell": "A1"}], "cols": [{"axis": "activity", "rows": [2]}],
             "rows": [{"axis": "region", "col": "A"}]}
    a = got(parse({"A1": "Заголовок", "A3": "2020 год", "B4": "Строительство", "A5": "Абай", "B5": 1,
                   "A6": "2021 год", "B7": "Промышленность", "A8": "Абай", "B8": 2}, block))
    assert a == {"B5": {"period": year(2020), "activity": "OKED:F", "region": "10"},
                 "B8": {"period": year(2021), "activity": "AGG:INDUSTRY", "region": "10"}}


PATH = {"header_rows": [1], "first_row": 2, "first_col": "D", "cols": [{"axis": "period", "rows": [1]}],
        "rows": [{"axis": "ITEM", "by": "path", "cols": ["A", "B"], "name_col": "C", "section": True}]}


def test_path_with_section_and_lower_levels_reset():
    p = parse({"D1": 2020, "C2": "I. ДОХОДЫ", "D2": 1, "C3": "НАЛОГОВЫЕ  ПОСТУПЛЕНИЯ", "D3": 2,
               "A4": "1", "C4": "Налоги", "D4": 3, "B5": "01", "C5": "Подоходный", "D5": 4,
               "A6": "2", "C6": "Сборы", "D6": 5, "C7": "II. ЗАТРАТЫ", "D7": 6, "A8": "01", "C8": "Услуги", "D8": 7}, PATH)
    assert [v["ITEM"] for v in got(p).values()] == [
        "I", "I/НАЛОГОВЫЕ ПОСТУПЛЕНИЯ", "I/НАЛОГОВЫЕ ПОСТУПЛЕНИЯ/1", "I/НАЛОГОВЫЕ ПОСТУПЛЕНИЯ/1/01",
        "I/НАЛОГОВЫЕ ПОСТУПЛЕНИЯ/2", "II", "II/01"]
    assert ("ITEM", "I/НАЛОГОВЫЕ ПОСТУПЛЕНИЯ/1/01", "Подоходный") in p.new_items


def test_region_resets_path():
    block = {**PATH, "rows": [{"axis": "region", "col": "C", "carry": True, "resets": ["ITEM"]},
                              {"axis": "ITEM", "by": "path", "cols": ["A", "B"], "name_col": "C"}]}
    a = got(parse({"D1": 2020, "C2": "Абай", "D2": 1, "A3": "241", "C3": "Фонд", "D3": 2,
                   "C4": "Акмолинская", "D4": 3, "B5": "005", "C5": "Дом", "D5": 4}, block))
    assert [(v["region"], v.get("ITEM")) for v in a.values()] == [
        ("10", None), ("10", "241"), ("11", None), ("11", "005")]


def test_column_label_changes_indicator():
    block = {**ROWS, "header_rows": [1], "cols": [{"axis": "activity", "rows": [1]}],
             "col_labels": {"Всего": {"indicator": "GRP", "activity": None}}}
    a = got(parse({"C1": "\nВсего", "D1": "Строительство", "A2": "10", "C2": 1, "D2": 2}, block,
                  constants={"indicator": "GVA", "period": "2020"}))
    assert (a["C2"], a["D2"]) == ({"indicator": "GRP", "region": "10", "period": year(2020)},
                                  {"indicator": "GVA", "activity": "OKED:F", "region": "10", "period": year(2020)})


def test_cells_axis_and_labels():
    p = parse({"A1": "Отчет об исполнении местного бюджета", "C1": 2020, "A2": "10", "C2": 1}, ROWS,
              cells=[{"cell": "A1", "labels": {"отчет об исполнении местного бюджета": {"LEVEL": "LOCAL"}}}])
    assert got(p)["C2"]["LEVEL"] == "LOCAL"


def test_cells_axis_missing():
    assert kinds(parse({"C1": 2020, "A2": "10", "C2": 1}, ROWS, cells=[{"axis": "period", "cell": "A9"}]))[0] == (
        "A9", "bad_period")


def test_notes_with_continuation_row():
    block = {**ROWS, "notes": {"for_col": "C", "amount_col": "D", "text_col": "E"}}
    p = parse({"C1": 2020, "D1": "сумма", "E1": "причина", "A2": "10", "C2": 5, "D2": 3, "E2": "первая",
               "D3": "0.0", "E3": "вторая", "A4": "11", "C4": 7}, block)
    assert len(got(p)) == 2
    assert [(n.ref, n.amount, n.text) for n in p.notes] == [("E2", D(3), "первая"), ("E3", D("0.0"), "вторая")]
    assert p.notes[0].axes == p.notes[1].axes == p.cells[0].axes


def test_unknown_heading_without_numbers_is_problem():
    assert kinds(parse({"B1": 2020, "A2": "Нечто", "A3": "краткосрочные", "B3": 1}, STICKY)) == [("A2", "unknown_label")]


def test_text_in_number_cell_is_bad_value():
    assert kinds(parse({"C1": 2020, "A2": "10", "C2": "н/д"}, ROWS)) == [("C2", "bad_value")]


def test_number_without_header_is_problem():
    assert kinds(parse({"C1": 2020, "A2": "10", "C2": 1, "D2": 2}, ROWS)) == [("D1", "bad_period")]


def test_number_without_any_row_label_is_problem():
    assert kinds(parse({"B1": 2020, "A2": "краткосрочные", "B2": 1, "B3": 2}, STICKY)) == [("A3", "unknown_label")]


def test_missing_row_axis_is_problem():
    block = {**ROWS, "rows": [{"axis": "region", "col": "A", "by": "code"}, {"axis": "LOAN_TERM", "col": "B"}]}
    assert kinds(parse({"C1": 2020, "B2": "краткосрочные", "C2": 1}, block)) == [("A2", "unknown_label")]


def test_stop_row_and_number_below_it():
    cells = {"C1": 2020, "A2": "10", "C2": 1, "A3": "Примечание: текст", "A4": "ещё текст"}
    assert len(got(parse(cells, ROWS, stop="примечание"))) == 1
    assert kinds(parse({**cells, "C5": 9}, ROWS, stop="примечание")) == [("C5", "bad_value")]


def test_number_above_first_row_is_problem():
    block = {**ROWS, "first_row": 3}
    cells = {"C1": 2020, "C2": 3, "A3": "10", "C3": 1}
    assert kinds(parse(cells, block)) == [("C2", "bad_value")]
    assert len(got(parse(cells, {**block, "skip_rows": [2]}))) == 1


TEMPLATES = [{"code": "gva", "signature": {"all": ["Валовая добавленная стоимость"], "none": ["промышленности"]}},
             {"code": "loans", "signature": {"all": ["кредиты"], "any": ["за период", "на конец периода"]}}]


def test_match_ignores_years_and_footnotes():
    a = sheet({"A1": "Валовая добавленная  стоимость 1)", "C4": "2025 год"})
    b = sheet({"A1": "ВАЛОВАЯ добавленная стоимость*", "C4": "2026 год 3)", "D4": "2027 год"})
    assert rules.matches(a, TEMPLATES) == rules.matches(b, TEMPLATES) == ["gva"]


def test_match_any_and_none():
    assert rules.matches(sheet({"A1": "Валовая добавленная стоимость промышленности"}), TEMPLATES) == []
    assert rules.matches(sheet({"A1": "Кредиты"}), TEMPLATES) == []
    assert rules.matches(sheet({"A1": "Кредиты", "A2": "млн, за период"}), TEMPLATES) == ["loans"]
    assert rules.matches(sheet({"A9": "Кредиты за период"}), TEMPLATES) == []


def test_match_ambiguous():
    s = sheet({"A1": "Валовая добавленная стоимость, кредиты за период"})
    assert rules.matches(s, TEMPLATES) == ["gva", "loans"]


@pytest.mark.parametrize("text", ["Строитель-ство"])
def test_hyphenated_header(text):
    block = {**ROWS, "cols": [{"axis": "activity", "rows": [1]}]}
    assert got(parse({"C1": text, "A2": "10", "C2": 1}, block))["C2"]["activity"] == "OKED:F"


def test_vertically_merged_header_is_read_once():
    block = {**ROWS, "header_rows": [1, 2], "first_row": 3, "cols": [{"axis": "period", "rows": [1, 2]}]}
    assert got(parse({"C1": "2000", "A3": "10", "C3": 1}, block, merged=["C1:C2"]))["C3"]["period"] == year(2000)


def test_repeated_header_rows_are_skipped():
    block = {**ROWS, "skip": "всего|в том числе"}
    a = got(parse({"C1": 2020, "A2": "10", "C2": 1, "C3": "в том числе:", "C4": "Всего", "A5": "11", "C5": 2}, block))
    assert list(a) == ["C2", "C5"]


def test_row_with_numbers_is_never_skipped():
    assert kinds(parse({"C1": 2020, "A2": "Всего", "C2": 1}, {**ROWS, "skip": "всего"})) == [("A2", "unknown_label")]


def test_period_taken_from_long_title():
    p = parse({"A1": "Отчет по состоянию\nна 1 октября  2026 года, тыс. тенге", "A2": "10", "C2": 1, "C1": "Всего"},
              {**ROWS, "cols": [], "ignore": "всего"},
              cells=[{"cell": "A1", "axis": "period", "regex": r"на \d+ \w+ \d{4} года"}])
    assert got(p)["C2"]["period"] == (date(2026, 10, 1),) * 2


def test_label_returns_path_to_upper_level():
    block = {**PATH, "mode": "sticky", "rows": [{"axis": "ITEM", "by": "path", "cols": ["A", "B"], "name_col": "C"}],
             "labels": {"Кредиты": {"GROUP": "CREDIT", "ITEM": {"level": 1}}, "Развитие": {"GROUP": "DEV", "ITEM": {"level": 1}}}}
    a = got(parse({"D1": 2020, "C2": "Кредиты", "D2": 1, "A3": "212", "C3": "Минсельхоз", "D3": 2, "C4": "Кредиты", "D4": 3,
                   "B5": "005", "C5": "Дом", "D5": 4, "C6": "Развитие", "D6": 5}, block))
    assert [(v["GROUP"], v.get("ITEM")) for v in a.values()] == [
        ("CREDIT", None), ("CREDIT", "212"), ("CREDIT", "212"), ("CREDIT", "212/005"), ("DEV", "212")]


def test_top_level_of_path_resets_group():
    block = {**PATH, "mode": "sticky", "labels": {"Итого": {}, "Кредиты": {"GROUP": "CREDIT", "ITEM": {"level": 1}}},
             "rows": [{"axis": "ITEM", "by": "path", "cols": ["A", "B"], "name_col": "C", "top_resets": ["GROUP"]}]}
    a = got(parse({"D1": 2020, "C2": "Итого", "D2": 9, "A3": "212", "C3": "Минсельхоз", "D3": 1, "C4": "Кредиты", "D4": 2,
                   "A5": "241", "C5": "Минэнерго", "D5": 3}, block))
    assert [(v.get("GROUP"), v.get("ITEM")) for v in a.values()] == [
        (None, None), (None, "212"), ("CREDIT", "212"), (None, "241")]


def test_block_start_in_any_column():
    """Столбец подписи сдвигается, когда в файл добавляют периоды."""
    cells = {"E1": "к 2019 году", "C2": 2020, "A3": "10", "C3": 1}
    block = {**ROWS, "header_rows": [2], "first_row": 3, "cols": [{"axis": "period", "rows": [2]}],
             "start": {"col": "*", "regex": "к 2019 году"}}
    assert list(got(parse(cells, block))) == ["C3"]


def test_heading_row_may_hold_only_zeros():
    block = {**ROWS, "mode": "sticky", "rows": [{"axis": "region", "col": "A", "carry": True}],
             "labels": {"Оплата": {}}, "headings": "абай|акмолинская"}
    cells = {"C1": 2020, "A2": "Абай", "C2": 0, "A3": "Оплата", "C3": 5}
    assert got(parse(cells, block)) == {"C3": {"region": "10", "period": year(2020)}}
    assert kinds(parse({**cells, "C2": 7}, block)) == [("C2", "bad_value")]


def test_block_constants():
    block = {**ROWS, "constants": {"unit": "V"}}
    assert parse({"C1": 2020, "A2": "10", "C2": 1}, block).cells[0].axes["unit"] == "V"


def test_year_of_header_from_cell():
    """Год стоит над таблицей, в шапке только кварталы."""
    block = {**ROWS, "start": {"col": "A", "regex": "20\\d\\d"}, "header_rows": [2], "first_row": 3,
             "cols": [{"axis": "period", "rows": [2], "year_cell": "A1"}]}
    a = got(parse({"A1": "2010", "C2": "год", "A3": "10", "C3": 1, "A5": "2011", "C6": "год", "A7": "10", "C7": 2}, block))
    assert (a["C3"]["period"], a["C7"]["period"]) == (year(2010), year(2011))


def test_cumulative_column():
    """Соседние столбцы: отдельный месяц и период с начала года."""
    block = {**ROWS, "cols": [], "col_labels": {"месяц": {}, "с начала года": {"cumulative": True}},
             "rows": [{"axis": "period", "col": "A", "carry_year": True}]}
    a = got(parse({"C1": "месяц", "D1": "с начала года", "A2": "2021 г.", "A3": "Март", "C3": 1, "D3": 3}, block))
    assert a["C3"] == {"period": (date(2021, 3, 1), date(2021, 3, 31))}
    assert a["D3"] == {"period": (date(2021, 1, 1), date(2021, 3, 31))}


@pytest.mark.parametrize("key, expected", [("previous_year", (date(2025, 1, 1), date(2025, 12, 31))),
                                           ("year_end", (date(2026, 12, 31), date(2026, 12, 31)))])
def test_period_shift(key, expected):
    """Выпуск в столбце «на 1 января 2026» относится к 2025 году; остатки «2026» это конец года."""
    header = "на 1 января 2026 г." if key == "previous_year" else 2026
    a = got(parse({"C1": header, "A2": "10", "C2": 1}, {**ROWS, "constants": {key: True}}))
    assert a["C2"] == {"region": "10", "period": expected}


def test_carried_year_stays_in_its_table():
    """Вторая таблица без года в шапке: ошибка, а не год из первой таблицы."""
    block = {**ROWS, "start": {"col": "A", "regex": "таблица"}, "header_rows": [2], "first_row": 3,
             "cols": [{"axis": "period", "rows": [2], "carry_year": True}]}
    p = parse({"A1": "Таблица", "C2": "I квартал 2024", "A3": "10", "C3": 1,
               "A4": "Таблица", "C5": "I квартал", "A6": "10", "C6": 2}, block)
    assert kinds(p) == [("C5", "bad_period")]
