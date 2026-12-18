"""Очередь в PostgreSQL: подбор описания, поиск дубликатов, перенос листов."""
import time

from psycopg.types.json import Jsonb

from . import describe, errors, rules, staging, store

NEXT_SQL = """SELECT s.id, t.rules, f.release_date FROM staging.import_sheet s
              JOIN core.sheet_template t ON t.id = s.template_id JOIN staging.import_file f ON f.id = s.file_id
              WHERE s.status = 'queued' ORDER BY s.file_id, t.priority, s.sheet_no
              LIMIT 1 FOR UPDATE OF s SKIP LOCKED"""


def route(conn) -> bool:
    """Проверенным листам подбирает описание и ставит их в очередь. Повторы отсеивает. True, если есть новые листы."""
    templates = [dict(zip(("id", "code", "signature"), r)) for r in conn.execute(
        "SELECT id, code, signature FROM core.sheet_template ORDER BY code")]
    ids = {t["code"]: t["id"] for t in templates}
    waiting = conn.execute("""SELECT s.id, s.file_id, s.content_hash, f.release_date, s.status FROM staging.import_sheet s
                              JOIN staging.import_file f ON f.id = s.file_id
                              WHERE s.status IN ('verified', 'needs_template') ORDER BY s.id FOR UPDATE OF s""").fetchall()
    for sheet_id, file_id, digest, release, _ in waiting:
        codes = rules.matches(staging.read_rows(conn, sheet_id, 8), templates)
        if len(codes) != 1:
            why = f"подходит несколько описаний: {', '.join(codes)}" if codes else "нет описания структуры листа"
            conn.execute("UPDATE staging.import_sheet SET status = 'needs_template', error = %s WHERE id = %s", [why, sheet_id])
            continue
        # тот же лист уже обработан, и после него не было листов этого описания из более поздних файлов,
        # даже если они ещё ждут очереди: их числа могут записаться после этой проверки
        twin = conn.execute("""SELECT d.id FROM staging.import_sheet d
                               WHERE d.content_hash = %(h)s AND d.template_id = %(t)s AND d.status = 'done'
                                 AND NOT EXISTS (SELECT 1 FROM staging.import_sheet x WHERE x.template_id = %(t)s
                                                 AND x.status <> 'duplicate' AND x.file_id > d.file_id
                                                 AND x.file_id <> %(f)s)
                               ORDER BY d.id DESC LIMIT 1""", {"h": digest, "t": ids[codes[0]], "f": file_id}).fetchone()
        if twin:
            conn.execute("""UPDATE staging.import_sheet SET status = 'duplicate', duplicate_of_id = %s, template_id = %s,
                                   error = NULL, processed_at = now() WHERE id = %s""", [twin[0], ids[codes[0]], sheet_id])
            # числа подтверждены более новой публикацией
            conn.execute("UPDATE core.observation SET release_date = %s WHERE sheet_id = %s AND release_date < %s",
                         [release, twin[0], release])
        else:
            conn.execute("UPDATE staging.import_sheet SET status = 'queued', template_id = %s, error = NULL WHERE id = %s",
                         [ids[codes[0]], sheet_id])
    conn.commit()
    return any(w[-1] == "verified" for w in waiting)


def process_next(conn) -> int | None:
    """Переносит один лист из очереди целиком или не переносит ничего. Возвращает номер листа."""
    if (row := conn.execute(NEXT_SQL).fetchone()) is None:
        conn.commit()
        return None
    sheet_id, sheet_rules, release = row
    status, error, result, problems = "done", None, None, []
    try:
        with conn.transaction():
            parsed = rules.parse(staging.read_rows(conn, sheet_id), sheet_rules, store.DbLookup(conn), release)
            if problems := parsed.problems:
                status = "needs_mapping" if all(p.kind == "unknown_label" for p in problems) else "failed"
                error = f"замечаний: {len(problems)}. " + "; ".join(f"{p.ref}: {p.text}" for p in problems[:5])
            elif not parsed.cells:
                status, error = "failed", "на листе не найдено ни одного значения"
            else:
                result = store.save(conn, sheet_id, parsed)
    except Exception as e:  # ошибка одного листа не останавливает остальные, текст виден в error
        status, error, result = "failed", f"{type(e).__name__}: {e}"[:2000], None
    if status != "done":
        conn.execute("DELETE FROM core.import_issue WHERE sheet_id = %s AND NOT resolved", [sheet_id])
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO core.import_issue (sheet_id, cell_ref, kind, details, description) VALUES (%s, %s, %s, %s, %s)",
                            [(sheet_id, p.ref, p.kind, Jsonb({"текст": p.text}), describe.problem(p.kind, p.ref, p.text)) for p in problems])
    conn.execute("UPDATE staging.import_sheet SET status = %s, error = %s, result = %s, processed_at = now() WHERE id = %s",
                 [status, error, Jsonb(result) if result else None, sheet_id])
    conn.commit()
    return sheet_id


def run(conn, once: bool = False, pause: float = 5.0, checked=None) -> None:
    """checked: получает результат проверки файла после каждой обработанной очереди"""
    while True:
        before = errors.known(conn)
        fresh, worked = route(conn), False
        while process_next(conn) is not None:
            worked = True
        if worked:  # без свежей статистики первые отчёты после загрузки в разы медленнее
            conn.execute("ANALYZE core.series, core.series_item, core.observation")
            conn.commit()
        if checked and (fresh or worked):
            checked(errors.check(conn, before=before))
        if once:
            return
        time.sleep(pause)


def requeue(conn, sheet_id: int) -> None:
    """Ставит лист в очередь повторно: после дополнения справочника или исправления описания."""
    row = conn.execute("""SELECT s.template_id, s.cells_in_file = s.cells_loaded AND s.status <> 'loading',
                                 EXISTS (SELECT 1 FROM staging.import_row r WHERE r.sheet_id = s.id)
                          FROM staging.import_sheet s WHERE s.id = %s""", [sheet_id]).fetchone()
    if row is None:
        raise ValueError(f"Лист {sheet_id} не найден")
    template, verified, has_rows = row
    if not has_rows:
        raise ValueError(f"Лист {sheet_id}: строки уже удалены, загрузите файл заново")
    if not verified:
        raise ValueError(f"Лист {sheet_id} не прошёл сверку с файлом")
    conn.execute("UPDATE staging.import_sheet SET status = %s, error = NULL WHERE id = %s",
                 ["queued" if template else "verified", sheet_id])
    conn.commit()
