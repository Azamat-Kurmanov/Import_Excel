"""Запись разобранного листа: справочники, ряды, значения, версии и расхождения."""
import calendar
import re
from collections import Counter
from datetime import date
from decimal import Decimal

from psycopg.types.json import Jsonb

from . import describe, normalize
from .rules import Parsed

NEW_RELEASE_TOLERANCE = Decimal("1e-9")
OTHER_SHEET_TOLERANCE = Decimal("1e-6")  # меньшая разница между листами одной даты это округление источника
_MAIN = ("source", "indicator", "unit", "region")
# ponytail: одна блокировка на все записи; если нужны параллельные записи, блокировать по рядам
LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext('ecc_import.store'))"


class SheetError(Exception):
    """Лист нельзя перенести, данные не записаны."""


_LOOKUP_SQL = {  # id, код, имя, псевдонимы, родитель, схема
    "source": "SELECT id, code, name, '{}'::text[], NULL::int, NULL FROM core.source",
    "unit": "SELECT id, code, name, aliases, NULL::int, NULL FROM core.unit",
    "region": "SELECT id, kato, name, aliases, parent_id, NULL FROM core.region",
    "indicator": "SELECT id, code, name, '{}'::text[], parent_id, NULL FROM core.indicator",
    "activity": "SELECT id, scheme || ':' || code, name, aliases, parent_id, scheme FROM core.activity",
}
_ITEM_SQL = """SELECT i.id, i.code, i.name, i.aliases, i.parent_id, NULL, c.code FROM core.classifier_item i
               JOIN core.classifier c ON c.id = i.classifier_id"""
_CODE_ONLY = {"BOP_ITEM", "BUDGET_ITEM"}  # одинаковые подписи у разных статей, поиск только по коду


class DbLookup:
    """Поиск по справочникам: подпись или код → код. Реализует rules.Lookup."""

    def __init__(self, conn):
        self.ids: dict[tuple[str, str], int] = {}
        self.ambiguous: dict[tuple, set[str]] = {}
        self._labels: dict[tuple, str | None] = {}
        rows = [(axis, *r) for axis, q in _LOOKUP_SQL.items() for r in conn.execute(q)]
        rows += [(r[6], *r[:6]) for r in conn.execute(_ITEM_SQL)]
        parents = {(axis, id_): parent for axis, id_, _, _, _, parent, _ in rows}
        owner: dict[tuple, tuple[int, str]] = {}

        def ancestor(axis, upper, lower):
            while (lower := parents.get((axis, lower))) is not None:
                if lower == upper:
                    return True
            return False

        for axis, id_, code, name, aliases, _, scheme in rows:
            self.ids[axis, code] = id_
            if axis in _CODE_ONLY:
                continue
            for text in {normalize.label(t) for t in (name, *aliases)}:
                key = (axis, scheme, text)
                other = owner.get(key)
                if other is None or ancestor(axis, id_, other[0]):
                    owner[key] = (id_, code)
                elif not ancestor(axis, other[0], id_):
                    self.ambiguous.setdefault(key, {other[1]}).add(code)
        self._labels = {k: c for k, (_, c) in owner.items() if k not in self.ambiguous}

    def find(self, axis: str, text, by: str = "label", scheme: list[str] | None = None) -> str | None:
        schemes = (scheme or ["OKED", "AGG"]) if axis == "activity" else [None]
        if by == "code":
            code = re.sub(r"\s", "", str(text))
            for s in schemes:
                if (axis, full := f"{s}:{code}" if s else code) in self.ids:
                    return full
        for s in schemes:
            if found := self._labels.get((axis, s, normalize.label(text))):
                return found
        return None


_MONTHS = "январь февраль март апрель май июнь июль август сентябрь октябрь ноябрь декабрь".split()
_GENITIVE = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()


def period_name(start: date, end: date) -> str:
    if start == end:
        return f"на {start.day} {_GENITIVE[start.month - 1]} {start.year}"
    whole = start.day == 1 and start.year == end.year and end.day == calendar.monthrange(end.year, end.month)[1]
    if not whole:
        return f"{start:%d.%m.%Y} – {end:%d.%m.%Y}"
    a, b, y = start.month, end.month, start.year
    if (a, b) == (1, 12):
        return f"{y} год"
    if (a, b) == (1, 6):
        return f"I полугодие {y}"
    if (a, b) == (1, 9):
        return f"9 месяцев {y}"
    if a % 3 == 1 and b == a + 2:
        return f"{('I', 'II', 'III', 'IV')[a // 3]} квартал {y}"
    return f"{_MONTHS[a - 1]} {y}" if a == b else f"{_MONTHS[a - 1]}-{_MONTHS[b - 1]} {y}"


def save(conn, sheet_id: int, parsed: Parsed) -> dict[str, int]:
    """Переносит лист. Транзакцией управляет вызывающий."""
    conn.execute(LOCK_SQL)
    values, notes, count = resolve(conn, parsed)
    series = _series(conn, {s for s, _ in values})
    _write(conn, sheet_id, {(series[s], p): c for (s, p), c in values.items()}, count, {i: s for s, i in series.items()})
    _write_notes(conn, sheet_id, [(n, (series[s], p)) for n, (s, p) in notes], count)
    return dict(count)


def resolve(conn, parsed: Parsed):
    """Находит ряд и период каждого числа и пояснения. Заводит недостающие статьи и периоды."""
    _add_items(conn, parsed.new_items)
    lookup = DbLookup(conn)
    classifiers = dict(conn.execute("SELECT code, id FROM core.classifier").fetchall())
    periods = _periods(conn, {a["period"] for c in (*parsed.cells, *parsed.notes) if (a := c.axes).get("period")})

    def key(x):
        """(ряд, период), где ряд = (источник, показатель, единица, регион, отрасль, разрезы)"""
        axes = {k: v for k, v in x.axes.items() if v is not None}
        if lost := [a for a in (*_MAIN, "period") if a not in axes]:
            raise SheetError(f"{x.ref}: не определено: {', '.join(lost)}")
        main, items = [], []
        for axis, code in axes.items():
            if axis != "period" and (axis, code) not in lookup.ids:
                raise SheetError(f"{x.ref}: в справочнике {axis} нет кода {code}")
            if axis not in (*_MAIN, "activity", "period"):
                items.append((classifiers[axis], lookup.ids[axis, code]))
        main = [lookup.ids[a, axes[a]] for a in _MAIN]
        activity = lookup.ids["activity", axes["activity"]] if "activity" in axes else None
        return (*main, activity, tuple(sorted(items))), periods[axes["period"]]

    count = Counter(dict.fromkeys(("inserted", "unchanged", "updated", "conflict", "outdated", "notes"), 0))
    values: dict[tuple, object] = {}
    for c in parsed.cells:
        k = key(c)
        if (same := values.setdefault(k, c)) is not c:
            if (same.amount, same.mark) != (c.amount, c.mark):
                raise SheetError(f"{same.ref} и {c.ref}: разные значения для одного показателя и периода")
            count["unchanged"] += 1

    notes = [(n, key(n)) for n in parsed.notes]
    if lost := [n.ref for n, k in notes if k not in values]:
        raise SheetError(f"{', '.join(lost[:10])}: пояснение без значения")
    return values, notes, count


def _add_items(conn, new_items):
    """Заводит статьи, которых нет в справочнике. Родитель определяется по пути кода."""
    allowed = dict(conn.execute("SELECT code, id FROM core.classifier WHERE auto_create").fetchall())
    known = {(cl, code): id_ for id_, code, cl in conn.execute(
        """SELECT i.id, i.code, i.classifier_id FROM core.classifier_item i
           JOIN core.classifier c ON c.id = i.classifier_id WHERE c.auto_create""")}
    order = len(known)
    for classifier, code, name in new_items:
        if classifier not in allowed:
            raise SheetError(f"Справочник {classifier} пополняется только вручную: {code} {name}")
        cl = allowed[classifier]
        if (cl, code) in known:
            continue
        parent, up = None, code
        while parent is None and "/" in up:
            up = up.rpartition("/")[0]
            parent = known.get((cl, up))
        order += 1
        known[cl, code] = conn.execute(
            """INSERT INTO core.classifier_item (classifier_id, code, name, parent_id, sort_order)
               VALUES (%s, %s, %s, %s, %s) RETURNING id""", [cl, code, name, parent, order * 10]).fetchone()[0]


def _periods(conn, spans) -> dict[tuple[date, date], int]:
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO core.period (start_date, end_date, name) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        [(*s, period_name(*s)) for s in sorted(spans)])
    return {(a, b): i for a, b, i in conn.execute("SELECT start_date, end_date, id FROM core.period")}


def _series(conn, wanted: set[tuple]) -> dict[tuple, int]:
    def dim(items):
        return "|".join(f"{c}:{i}" for c, i in items)

    indicators = list({s[1] for s in wanted})

    def existing():
        return {tuple(r[1:]): r[0] for r in conn.execute(
            """SELECT id, source_id, indicator_id, unit_id, region_id, activity_id, dimension_key
               FROM core.series WHERE indicator_id = ANY(%s)""", [indicators])}
    ids = existing()
    new = [s for s in wanted if (*s[:5], dim(s[5])) not in ids]
    if new:
        with conn.cursor() as cur, cur.copy("""COPY core.series (source_id, indicator_id, unit_id, region_id, activity_id,
                                                                 dimension_key) FROM STDIN""") as copy:
            for s in new:
                copy.write_row([*s[:5], dim(s[5])])
        ids = existing()
        with conn.cursor() as cur, cur.copy("COPY core.series_item (series_id, classifier_id, item_id) FROM STDIN") as copy:
            for s in new:
                for c, i in s[5]:
                    copy.write_row([ids[*s[:5], dim(s[5])], c, i])
    return {s: ids[*s[:5], dim(s[5])] for s in wanted}


def _differ(a, b, tolerance) -> bool:
    if a is None or b is None:
        return a is not b
    return abs(a - b) > tolerance * max(abs(a), abs(b))


def differs(c, amount, mark, other_sheet: bool) -> bool:
    return c.mark != mark or _differ(c.amount, amount, OTHER_SHEET_TOLERANCE if other_sheet else NEW_RELEASE_TOLERANCE)


def _write(conn, sheet_id, values, count, axes):
    """axes: номер ряда → его источник, показатель, единица, регион, отрасль и разрезы"""
    file_id, sheet_no, sheet_name, template_id, priority, release = conn.execute(
        """SELECT s.file_id, s.sheet_no, s.sheet_name, s.template_id, t.priority, f.release_date FROM staging.import_sheet s
           JOIN staging.import_file f ON f.id = s.file_id JOIN core.sheet_template t ON t.id = s.template_id
           WHERE s.id = %s""", [sheet_id]).fetchone()
    conn.execute("DELETE FROM core.import_issue WHERE sheet_id = %s AND NOT resolved", [sheet_id])
    # лист перенесён повторно по исправленному описанию: его прежние значения с неверным ключом уходят в историю
    # ponytail: число другого листа, которое они когда-то вытеснили, само не вернётся, тот лист нужно тоже поставить в очередь
    own = conn.execute("SELECT series_id, period_id FROM core.observation WHERE sheet_id = %s", [sheet_id]).fetchall()
    stale = [r for r in own if r not in values]
    old = {tuple(r[:2]): r[2:] for r in conn.execute(
        """SELECT o.series_id, o.period_id, o.amount, o.mark, o.release_date, o.sheet_id, s.file_id, s.template_id,
                  t.priority, s.sheet_no, s.sheet_name, o.cell_ref
           FROM core.observation o JOIN staging.import_sheet s ON s.id = o.sheet_id
           JOIN core.sheet_template t ON t.id = s.template_id WHERE o.series_id = ANY(%s)""", [list({k[0] for k in values})])}
    insert, replace, confirm, issues, names = [], [], [], [], None
    for k, c in values.items():
        row = (*k, c.amount, c.mark, release, sheet_id, c.ref)
        if k not in old:
            insert.append(row)
            count["inserted"] += 1
            continue
        amount, mark, old_release, old_sheet, old_file, old_template, old_priority, old_no, old_name, old_ref = old[k]
        other_sheet = release == old_release and template_id != old_template
        if not differs(c, amount, mark, other_sheet):
            count["unchanged"] += 1
            if release > old_release or (template_id == old_template and (release, file_id) > (old_release, old_file)):
                confirm.append((release, sheet_id, c.ref, *k))
            continue
        # одинаковое описание в одном файле: разные листы спорят, тот же лист исправляет себя
        sibling = release == old_release and file_id == old_file and sheet_id != old_sheet
        if other_sheet or sibling:
            kind, wins = "conflict", (priority, sheet_no) < (old_priority, old_no)  # не зависит от порядка переноса
        elif (release, file_id) >= (old_release, old_file):
            kind, wins = "updated", True
        else:
            kind, wins = "outdated", False
        count[kind] += 1
        if wins:
            replace.append(row)
        if kind != "updated":
            names = names or describe.Names(conn)
            subject = names.subject((axes[k[0]], k[1]))
            here, there = (sheet_name, c.ref, c.amount, c.mark), (old_name, old_ref, amount, mark)
            issues.append((sheet_id, c.ref, kind, Jsonb({
                "в базе": str(mark if amount is None else amount), "на листе": str(c.mark if c.amount is None else c.amount),
                "лист в базе": old_sheet, "записано": "с листа" if wins else "без изменений"}),
                describe.outdated(subject, here, there, old_release) if kind == "outdated"
                else describe.conflict(subject, here, there, sheet_name if wins else old_name)))

    copy_sql = "COPY core.observation (series_id, period_id, amount, mark, release_date, sheet_id, cell_ref) FROM STDIN"
    with conn.cursor() as cur:
        with cur.copy(copy_sql) as copy:
            for row in insert:
                copy.write_row(row)
        cur.executemany(
            """WITH gone AS (DELETE FROM core.observation WHERE series_id = %s AND period_id = %s RETURNING *)
               INSERT INTO core.observation_history (series_id, period_id, amount, mark, release_date, sheet_id, cell_ref)
               SELECT series_id, period_id, amount, mark, release_date, sheet_id, cell_ref FROM gone""", stale)
        cur.executemany(
            """INSERT INTO core.observation_history (series_id, period_id, amount, mark, release_date, sheet_id, cell_ref)
               SELECT series_id, period_id, amount, mark, release_date, sheet_id, cell_ref
               FROM core.observation WHERE series_id = %s AND period_id = %s""", [r[:2] for r in replace])
        cur.executemany(
            """UPDATE core.observation SET amount = %s, mark = %s, release_date = %s, sheet_id = %s, cell_ref = %s,
                      updated_at = now() WHERE series_id = %s AND period_id = %s""", [(*r[2:], *r[:2]) for r in replace])
        cur.executemany("UPDATE core.observation SET release_date = %s, sheet_id = %s, cell_ref = %s WHERE series_id = %s AND period_id = %s", confirm)
        cur.executemany("INSERT INTO core.import_issue (sheet_id, cell_ref, kind, details, description) VALUES (%s, %s, %s, %s, %s)", issues)


def _write_notes(conn, sheet_id, notes, count):
    # пояснения относятся к действующему значению: у значений этого листа они заменяются целиком
    conn.execute("""DELETE FROM core.observation_note n USING core.observation o
                    WHERE (o.series_id, o.period_id) = (n.series_id, n.period_id) AND o.sheet_id = %s""", [sheet_id])
    current = {tuple(r) for r in conn.execute("SELECT series_id, period_id FROM core.observation WHERE sheet_id = %s", [sheet_id])}
    lines = Counter()
    rows = []
    for n, k in notes:
        lines[k] += 1
        if k in current:
            rows.append((*k, lines[k], n.amount, n.text))
        count["notes"] += 1
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO core.observation_note (series_id, period_id, line_no, amount, note) VALUES (%s, %s, %s, %s, %s)", rows)
