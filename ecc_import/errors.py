"""Ошибки файла: сверяет все листы между собой и обновляет таблицу core.import_issue. Числа не записывает."""
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from . import describe, rules, staging, store


@dataclass
class Issue:
    sheet_id: int
    sheet_no: int
    sheet: str
    ref: str | None  # None: ошибка относится ко всему листу
    kind: str
    details: dict
    description: str | None
    other: str | None = None  # имя листа, с которым расхождение

    @property
    def key(self):
        # ponytail: ошибка узнаётся по имени листа и ячейке; если в файл вставить строку, она станет «исправленной» и «новой»
        return self.sheet, self.ref, self.kind, self.other


@dataclass
class Result:
    file_id: int
    file_name: str
    fixed: list[Issue] = field(default_factory=list)
    left: list[Issue] = field(default_factory=list)
    new: list[Issue] = field(default_factory=list)
    unchecked: list[Issue] = field(default_factory=list)  # лист не прочитан или его нет в файле, судить нельзя


def known(conn) -> list[Issue]:
    """Ошибки, записанные сейчас в таблице. outdated не ошибка файла: в базе уже есть более новое число."""
    return [Issue(*r) for r in conn.execute(
        """SELECT i.sheet_id, s.sheet_no, s.sheet_name, i.cell_ref, i.kind, i.details, i.description,
                  coalesce(i.details->>'другой лист', o.sheet_name)
           FROM core.import_issue i JOIN staging.import_sheet s ON s.id = i.sheet_id
           LEFT JOIN staging.import_sheet o ON o.id = (i.details->>'лист в базе')::bigint
           WHERE i.kind <> 'outdated' ORDER BY s.sheet_no, i.id""")]


def check(conn, file_id: int | None = None, before: list[Issue] | None = None) -> Result:
    """Проверяет файл (по умолчанию последний). Исправленные ошибки удаляет из таблицы, новые добавляет."""
    row = conn.execute("""SELECT id, file_name FROM staging.import_file
                          WHERE status = 'loaded' AND (%(f)s::bigint IS NULL OR id = %(f)s)
                          ORDER BY id DESC LIMIT 1""", {"f": file_id}).fetchone()
    if row is None:
        raise ValueError("Нет загруженных файлов" if file_id is None else f"Файл {file_id} не найден")
    result = Result(*row)
    before = known(conn) if before is None else before
    found, readable, parsed, compared = _find(conn, result.file_id)
    old, now = {e.key for e in before}, {e.key for e in found}
    for e in found:
        (result.left if e.key in old else result.new).append(e)
    for e in before:
        if e.key not in now:
            checked = {e.sheet, e.other} <= compared if e.kind == "conflict" else e.sheet in (parsed if e.ref else readable)
            (result.fixed if checked else result.unchecked).append(e)
    with conn.transaction():
        conn.execute("""DELETE FROM core.import_issue i USING staging.import_sheet s
                        WHERE s.id = i.sheet_id AND (i.kind <> 'outdated' OR s.file_id <> %s)""", [result.file_id])
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO core.import_issue (sheet_id, cell_ref, kind, details, description) VALUES (%s, %s, %s, %s, %s)",
                            [(e.sheet_id, e.ref, e.kind, Jsonb(e.details), e.description) for e in (*found, *result.unchecked)])
    conn.commit()
    return result


def _problem(sheet_id, no, name, ref, kind, text) -> Issue:
    return Issue(sheet_id, no, name, ref, kind, {"текст": text}, describe.problem(kind, ref, text))


def _find(conn, file_id):
    """Ошибки файла и имена листов: строки на месте, лист разобран, числа сверены с другими листами."""
    templates = {code: dict(code=code, signature=sig, rules=r, priority=p) for code, sig, r, p in conn.execute(
        "SELECT code, signature, rules, priority FROM core.sheet_template ORDER BY code")}
    found, readable, parsed, compared, queue = [], set(), set(), set(), []
    for sheet_id, no, name, release, broken in conn.execute(
            """SELECT s.id, s.sheet_no, s.sheet_name, f.release_date,
                      CASE WHEN s.status = 'failed' AND s.processed_at IS NULL THEN s.error END
               FROM staging.import_sheet s JOIN staging.import_file f ON f.id = s.file_id
               WHERE s.file_id = %s AND (s.cells_in_file = 0 OR EXISTS
                     (SELECT 1 FROM staging.import_row r WHERE r.sheet_id = s.id)) ORDER BY s.sheet_no""",
            [file_id]).fetchall():
        readable.add(name)
        codes = rules.matches(staging.read_rows(conn, sheet_id, 8), list(templates.values()))
        if broken:
            found.append(_problem(sheet_id, no, name, None, "bad_value", broken))
        elif len(codes) != 1:
            text = f"подходит несколько описаний: {', '.join(codes)}" if codes else "нет описания структуры листа"
            found.append(_problem(sheet_id, no, name, None, "unknown_label", text))
        else:
            queue.append((templates[codes[0]]["priority"], no, sheet_id, name, templates[codes[0]], release))

    first = {}  # (ряд, период): число самого главного листа, как при переносе
    with conn.transaction(force_rollback=True):  # новые статьи и периоды нужны только на время сверки
        conn.execute(store.LOCK_SQL)
        for _, no, sheet_id, name, t, release in sorted(queue, key=lambda q: q[:2]):
            try:
                with conn.transaction():
                    sheet = staging.read_rows(conn, sheet_id)
                    p = rules.parse(sheet, t["rules"], store.DbLookup(conn), release)
                    parsed.add(name)
                    found += [_problem(sheet_id, no, name, x.ref, x.kind, x.text) for x in p.problems]
                    if p.problems:
                        continue
                    if not p.cells:
                        raise store.SheetError("на листе не найдено ни одного значения")
                    values = store.resolve(conn, p)[0]
            except Exception as e:  # как при переносе: ошибка одного листа не мешает проверить остальные
                text = str(e) if isinstance(e, store.SheetError) else f"{type(e).__name__}: {e}"
                found.append(_problem(sheet_id, no, name, None, "bad_value", text))
                continue
            compared.add(name)
            names = None

            def title(ref):
                """Название строки: первая текстовая ячейка"""
                cells = sheet.rows[int(ref.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))]
                return next((" ".join(v.split()) for v in cells.values() if isinstance(v, str)), None)
            for k, c in values.items():
                amount, mark, ref, other, code, label = first.setdefault(
                    k, (c.amount, c.mark, c.ref, name, t["code"], title(c.ref) if t["code"].startswith("bop") else None))
                if other != name and store.differs(c, amount, mark, code != t["code"]):
                    names = names or describe.Names(conn)
                    found.append(Issue(sheet_id, no, name, c.ref, "conflict", {
                        "на листе": str(c.mark if c.amount is None else c.amount), "другой лист": other,
                        "ячейка другого листа": ref, "на другом листе": str(mark if amount is None else amount)},
                        describe.conflict(names.subject(k), (name, c.ref, c.amount, c.mark), (other, ref, amount, mark),
                                          other, (title(c.ref), label)), other))
    found.sort(key=lambda e: e.sheet_no)
    return found, readable, parsed, compared
