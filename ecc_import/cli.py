"""Команды: python -m ecc_import init | load | work | verify | status | issues | errors | requeue | report | cleanup"""
import argparse
import sys
from datetime import date
from pathlib import Path

import openpyxl
import psycopg
from openpyxl.styles import Font

from . import db, errors, reader, report, staging, worker


STORAGE = db.ROOT / "storage"
ERRORS = db.ROOT / "errors" / "Errors.xlsx"


def _init(conn, args):
    db.init_schema(conn)
    db.load_seeds(conn, db.ROOT / "db" / "seeds")
    db.load_templates(conn, db.ROOT / "templates")
    db.load_reports(conn, db.ROOT / "reports")
    worker.route(conn)
    print("База готова, справочники и описания загружены")


def _load(conn, args):
    file_id = staging.load_file(conn, args.file, args.date, STORAGE)
    rows = conn.execute("SELECT status, count(*) FROM staging.import_sheet WHERE file_id = %s GROUP BY 1 ORDER BY 1 DESC",
                        [file_id]).fetchall()
    print(f"Файл № {file_id} загружен во временные таблицы, листы: {', '.join(f'{s}: {n}' for s, n in rows)}")
    print("Перенос в основные таблицы выполняет команда work")


def _work(conn, args):
    worker.run(conn, args.once, checked=_show)
    print("Очередь пуста")


def _verify(conn, args):
    _show(errors.check(conn, args.file_id))


def _show(r):
    print(f"Проверка файла № {r.file_id} {r.file_name}")
    for title, issues in (("Исправлено, убрано из таблицы ошибок", r.fixed), ("Новые ошибки", r.new), ("Остались ошибки", r.left),
                          ("Не проверены: лист не прочитан или его нет в файле", r.unchecked)):
        if not issues:
            continue
        print(f"\n{title}: {len(issues)}")
        sheet = None
        for e in issues:
            if e.sheet != sheet:
                sheet = e.sheet
                print(f"  Лист {e.sheet_no}. {sheet}")
            print(f"    {e.ref or 'весь лист'}: {e.description}")
    total = len(r.new) + len(r.left) + len(r.unchecked)
    print(f"\nВсего ошибок: {total}, они в таблице core.import_issue" if total else "\nОшибок нет")


def _status(conn, args):
    if args.file_id is None:
        for i, name, day, error, sheets in conn.execute("""
                SELECT f.id, f.file_name, f.release_date, f.error,
                       (SELECT string_agg(status || ': ' || n, ', ' ORDER BY status) FROM
                           (SELECT status, count(*) n FROM staging.import_sheet WHERE file_id = f.id GROUP BY 1) x)
                FROM staging.import_file f ORDER BY f.id"""):
            print(f"№ {i}  {name}  дата публикации {day:%d.%m.%Y}  {sheets or error}")
        return
    rows = conn.execute("""SELECT id, sheet_no, sheet_name, status, coalesce(error, result::text, '')
                           FROM staging.import_sheet WHERE file_id = %s ORDER BY sheet_no""", [args.file_id]).fetchall()
    if not rows:
        raise ValueError(f"Файл {args.file_id} не найден")
    for i, no, name, status, note in rows:
        print(f"лист {i}  {no}. {name}  {status}  {note}")


def _issues(conn, args):
    for ref, kind, details, n in conn.execute("""SELECT cell_ref, kind, details, count(*) OVER () FROM core.import_issue
                                                 WHERE sheet_id = %s AND NOT resolved ORDER BY id""", [args.sheet_id]):
        print(f"{ref}  {kind}  " + ", ".join(f"{k}: {v}" for k, v in details.items()))


def _errors(conn, args):
    cur = conn.execute("""SELECT i.id, f.id, f.file_name, s.id, s.sheet_no, s.sheet_name, i.cell_ref, i.kind,
                                 i.description, i.details::text, i.resolved, i.created_at::timestamp(0)
                          FROM core.import_issue i JOIN staging.import_sheet s ON s.id = i.sheet_id
                          JOIN staging.import_file f ON f.id = s.file_id
                          ORDER BY i.id""")
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = "Ошибки"
    ws.append(["№", "№ файла", "Файл", "№ листа в базе", "№ листа в файле", "Лист", "Ячейка", "Вид", "Описание",
               "Подробности", "Разобрано", "Найдено"])
    n = 0
    for n, row in enumerate(cur, 1):
        ws.append(["Да" if v is True else "Нет" if v is False else v for v in row])
    for c in ws[1]:
        c.font = Font(bold=True)
    for c in ws.iter_rows(min_row=2):
        for cell in c:
            if isinstance(cell.value, str):
                cell.data_type = "s"  # текст с «=» в начале не должен стать формулой
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for col, width in zip("ABCDEFGHIJKL", (8, 9, 30, 10, 10, 30, 10, 14, 80, 50, 10, 20)):
        ws.column_dimensions[col].width = width
    out = Path(args.out or ERRORS)
    out.parent.mkdir(parents=True, exist_ok=True)
    book.save(out)
    print(f"{out}: ошибок {n}")


def _requeue(conn, args):
    worker.requeue(conn, args.sheet_id)
    print(f"Лист {args.sheet_id} снова в очереди")


def _report(conn, args):
    row = conn.execute("SELECT name, definition FROM core.report WHERE code = %s", [args.code]).fetchone()
    if row is None:
        known = ", ".join(r[0] for r in conn.execute("SELECT code FROM core.report ORDER BY code"))
        raise ValueError(f"Отчёта {args.code} нет. Есть: {known}")
    name, definition = row
    for spec in (*definition["rows"], *definition["columns"]):
        if spec["axis"] == "period":
            spec.update({k: v for k, v in (("from", args.first), ("to", args.last)) if v})
    table = report.build(conn, definition)
    if not table.cells:
        raise ValueError("По этому отчёту нет данных")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    report.write_xlsx(table, args.out, name)
    print(f"{args.out}: строк {len(table.row_keys)}, столбцов {len(table.col_keys)}")


def _cleanup(conn, args):
    print(f"Удалено строк: {staging.cleanup(conn)}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ecc_import", description="Импорт листов Excel в PostgreSQL")
    commands = p.add_subparsers(required=True, metavar="команда")

    def command(name, func, text):
        c = commands.add_parser(name, help=text, description=text)
        c.set_defaults(func=func)
        return c
    command("init", _init, "создать таблицы, загрузить или обновить справочники и описания")
    c = command("load", _load, "загрузить файл во временные таблицы")
    c.add_argument("file")
    c.add_argument("--date", type=date.fromisoformat, help="дата публикации ГГГГ-ММ-ДД, по умолчанию сегодня")
    c = command("work", _work, "перенести листы из очереди в основные таблицы")
    c.add_argument("--once", action="store_true", help="обработать очередь и выйти, иначе работать постоянно")
    c = command("verify", _verify, "проверить файл на прежние и новые ошибки, исправленные убрать из таблицы ошибок")
    c.add_argument("file_id", type=int, nargs="?", help="номер файла, по умолчанию последний загруженный")
    c = command("status", _status, "состояние файлов или листов одного файла")
    c.add_argument("file_id", type=int, nargs="?")
    for name, func, text in (("issues", _issues, "замечания по листу"), ("requeue", _requeue, "обработать лист повторно")):
        command(name, func, text).add_argument("sheet_id", type=int)
    c = command("errors", _errors, "выгрузить таблицу ошибок core.import_issue в Excel")
    c.add_argument("--out", help="файл, по умолчанию errors/Errors.xlsx в папке проекта")
    c = command("report", _report, "сохранить отчёт в Excel")
    c.add_argument("code")
    c.add_argument("--out", required=True)
    c.add_argument("--from", dest="first", type=int, metavar="ГОД")
    c.add_argument("--to", dest="last", type=int, metavar="ГОД")
    command("cleanup", _cleanup, "удалить временные строки старше 90 дней")
    args = p.parse_args(argv)
    try:
        with db.connect() as conn:
            args.func(conn, args)
        return 0
    except KeyboardInterrupt:
        return 0
    except (staging.DuplicateFile, reader.BadFile, report.ReportError, db.ConfigError, ValueError, OSError, psycopg.Error) as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
