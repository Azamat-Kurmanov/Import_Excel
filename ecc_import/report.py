"""Сборка широкого отчёта из узких строк по описанию. Числа только расставляются, без расчётов."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter


class ReportError(Exception):
    """Отчёт описан неверно или неоднозначно."""


@dataclass
class ReportTable:
    col_headers: list[tuple]
    row_headers: list[tuple]
    cells: list[list[Decimal | str | None]]
    col_keys: list[tuple]  # то же, что заголовки, но кодами; период = (начало, конец)
    row_keys: list[tuple]
    row_titles: tuple
    decimals: int | None


_MAIN = {"source": "Источник", "indicator": "Показатель", "unit": "Единица", "region": "Регион", "activity": "Отрасль"}
_DICTIONARY_SQL = """
    SELECT 'source', code, name, id FROM core.source UNION ALL SELECT 'indicator', code, name, id FROM core.indicator
    UNION ALL SELECT 'unit', code, name, id FROM core.unit UNION ALL SELECT 'region', kato, name, sort_order FROM core.region
    UNION ALL SELECT 'activity', scheme || ':' || code, name, sort_order FROM core.activity
    UNION ALL SELECT c.code, i.code, i.name, i.sort_order FROM core.classifier_item i JOIN core.classifier c ON c.id = i.classifier_id"""
_SERIES_SQL = """
    SELECT s.id, jsonb_build_object('source', so.code, 'indicator', i.code, 'unit', u.code, 'region', r.kato,
                                    'activity', a.scheme || ':' || a.code)
                 || coalesce((SELECT jsonb_object_agg(c.code, ci.code) FROM core.series_item si
                              JOIN core.classifier c ON c.id = si.classifier_id
                              JOIN core.classifier_item ci ON ci.id = si.item_id WHERE si.series_id = s.id), '{}')
    FROM core.series s JOIN core.source so ON so.id = s.source_id JOIN core.indicator i ON i.id = s.indicator_id
    JOIN core.unit u ON u.id = s.unit_id JOIN core.region r ON r.id = s.region_id
    LEFT JOIN core.activity a ON a.id = s.activity_id WHERE i.code = ANY(%s)"""
_YTD_ENDS = {(3, 31), (6, 30), (9, 30), (12, 31)}
_GRAINS = {
    "year": lambda a, b: a.month == 1 and a.day == 1 and (b.month, b.day) == (12, 31) and a.year == b.year,
    "quarter": lambda a, b: a.day == 1 and a.month % 3 == 1 and b.month == a.month + 2 and a.year == b.year,
    "ytd": lambda a, b: a.month == 1 and a.day == 1 and a != b and a.year == b.year and (b.month, b.day) in _YTD_ENDS,
    "month": lambda a, b: a != b and (a.year, a.month) == (b.year, b.month),
    "date": lambda a, b: a == b,
}


def _as_list(v):
    return v if isinstance(v, list) else [v]


def _periods(conn, spec: dict) -> dict[int, tuple[date, date, str]]:
    grains = _as_list(spec["grain"]) if spec.get("grain") else []
    if unknown := set(grains) - set(_GRAINS):
        raise ReportError(f"Неизвестный вид периода: {', '.join(unknown)}. Допустимы: {', '.join(_GRAINS)}")
    first, last = int(spec.get("from") or 1), int(spec.get("to") or 9999)
    return {i: (a, b, name) for i, a, b, name in conn.execute("SELECT id, start_date, end_date, name FROM core.period")
            if first <= a.year and b.year <= last and (not grains or any(_GRAINS[g](a, b) for g in grains))}


def build(conn, definition: dict) -> ReportTable:
    filters, rows, cols = definition.get("filters", {}), definition["rows"], definition["columns"]
    titles = {**_MAIN, **dict(conn.execute("SELECT code, name FROM core.classifier").fetchall())}
    names: dict[tuple, str] = {}
    order: dict[tuple, int] = {}
    for axis, code, name, position in conn.execute(_DICTIONARY_SQL):
        names[axis, code], order[axis, code] = name, position
    axes = [s["axis"] for s in (*rows, *cols)]
    for axis in (*filters, *axes, *(a for x in definition.get("exclude", []) for a in x)):
        if axis not in titles and (axis != "period" or axis in filters):
            raise ReportError(f"Неизвестный разрез: {axis}")
    for axis, wanted in filters.items():
        for n, code in enumerate(_as_list(wanted)):
            if code is not None and (axis, code) not in names:
                raise ReportError(f"В справочнике «{titles[axis]}» нет кода {code}")
            if isinstance(wanted, list):
                order[axis, code] = n  # список в фильтре задаёт и порядок вывода
    if "indicator" not in filters:
        raise ReportError("В фильтрах отчёта не указан показатель (indicator)")

    series = {i: a for i, a in conn.execute(_SERIES_SQL, [_as_list(filters["indicator"])])
              if all(a.get(axis) in _as_list(wanted) for axis, wanted in filters.items())
              and not any(all(a.get(axis) in _as_list(v) for axis, v in x.items()) for x in definition.get("exclude", []))}
    for axis, title in titles.items():
        found = {a.get(axis) for a in series.values()}
        if axis not in axes and len(found) > 1:
            some = ", ".join(sorted(names.get((axis, c), "без разреза") for c in found)[:5])
            raise ReportError(f"Данные различаются по разрезу «{title}» ({some}), укажите его в фильтрах, строках или столбцах")

    periods = _periods(conn, next((s for s in (*rows, *cols) if s["axis"] == "period"), {}))
    data = conn.execute("""SELECT series_id, period_id, amount, mark FROM core.observation
                           WHERE series_id = ANY(%s) AND period_id = ANY(%s)""", [list(series), list(periods)]).fetchall()
    if "period" not in axes and len({r[1] for r in data}) > 1:
        raise ReportError("В отчёте не указан период: добавьте его в строки или столбцы")

    def part(specs, s, p):
        return tuple(periods[p][:2] if x["axis"] == "period" else series[s].get(x["axis"]) for x in specs)

    values = {}
    row_of, col_of = {}, {}  # ключи считаются один раз на ряд и период
    for s, p, amount, mark in data:
        r = row_of.get((s, p)) or row_of.setdefault((s, p), part(rows, s, p))
        c = col_of.get((s, p)) or col_of.setdefault((s, p), part(cols, s, p))
        values[r, c] = mark if amount is None else amount

    period_names = {v[:2]: v[2] for v in periods.values()}

    def sort_key(specs):
        def key(k):
            # короткий период раньше длинного с тем же концом: IV квартал, затем год
            return [(v[1].toordinal(), -v[0].toordinal()) if s["axis"] == "period" else (order.get((s["axis"], v), -1), 0)
                    for s, v in zip(specs, k)]
        return key

    def header(specs, k):
        return tuple(period_names[v] if s["axis"] == "period" else names.get((s["axis"], v), "Всего") for s, v in zip(specs, k))

    row_keys = sorted({r for r, _ in values}, key=sort_key(rows))
    col_keys = sorted({c for _, c in values}, key=sort_key(cols))
    return ReportTable([header(cols, k) for k in col_keys], [header(rows, k) for k in row_keys],
                       [[values.get((r, c)) for c in col_keys] for r in row_keys], col_keys, row_keys,
                       tuple(titles.get(s["axis"], "Период") for s in rows), definition.get("decimals"))


def write_xlsx(table: ReportTable, path: Path, title: str = "") -> None:
    book = openpyxl.Workbook()
    ws = book.active
    left, levels = len(table.row_titles), len(table.col_headers[0]) if table.col_headers else 1
    top = levels + 1

    def put(row, col, v):
        if v is not None:
            cell = ws.cell(row, col, v)
            if isinstance(v, str):
                cell.data_type = "s"  # текст с «=» в начале не должен стать формулой
            return cell

    put(1, 1, title).font = Font(bold=True)
    for n, t in enumerate(table.row_titles, 1):
        put(top, n, t).font = Font(bold=True)
    for c, head in enumerate(table.col_headers, left + 1):
        for level, t in enumerate(head, 2):
            put(level, c, t).font = Font(bold=True)
    fmt = None if table.decimals is None else "#,##0" + ("." + "0" * table.decimals if table.decimals else "")
    for r, (head, line) in enumerate(zip(table.row_headers, table.cells), top + 1):
        for c, t in enumerate(head, 1):
            put(r, c, t)
        for c, v in enumerate(line, left + 1):
            cell = put(r, c, v)
            if cell is not None and fmt and isinstance(v, Decimal):
                cell.number_format = fmt
    ws.freeze_panes = ws.cell(top + 1, left + 1)
    for c in range(1, left + len(table.col_headers) + 1):
        ws.column_dimensions[get_column_letter(c)].width = 40 if c <= left else 16
    book.save(path)
