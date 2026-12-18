"""Загрузка файла во временные таблицы как есть, сверка и защита от повторной загрузки."""
import hashlib
import json
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from . import reader
from .reader import SheetData


class DuplicateFile(Exception):
    def __init__(self, file_id, created_at):
        super().__init__(f"Этот файл уже загружен: № {file_id}, {created_at:%d.%m.%Y %H:%M}")
        self.file_id, self.created_at = file_id, created_at


def _cells_json(cells: dict) -> str:
    # json.dumps не умеет Decimal, а через float число изменилось бы
    return "{" + ", ".join(f"{json.dumps(k)}: {v if isinstance(v, Decimal) else json.dumps(v, ensure_ascii=False)}"
                           for k, v in cells.items()) + "}"


def load_file(conn, path: Path, release_date: date | None = None, storage: Path = Path("storage")) -> int:
    path = Path(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    stored = Path(storage) / f"{digest}.xlsx"
    values = [path.name, digest, str(stored), release_date or date.today()]
    insert = """INSERT INTO staging.import_file (file_name, file_hash, stored_path, release_date, status, error)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING id"""
    try:
        # одна транзакция: прерванная загрузка не оставляет следов и не мешает повтору
        with conn.transaction():
            file_id = conn.execute(insert, [*values, "loading", None]).fetchone()[0]
            for sheet in reader.read_sheets(path):
                _load_sheet(conn, file_id, sheet)
            stored.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, stored)
            conn.execute("UPDATE staging.import_file SET status = 'loaded' WHERE id = %s", [file_id])
    except psycopg.errors.UniqueViolation as e:
        if e.diag.constraint_name != "import_file_hash_uq":
            raise
        row = conn.execute("""SELECT id, created_at FROM staging.import_file
                              WHERE file_hash = %s AND status <> 'failed'""", [digest]).fetchone()
        raise DuplicateFile(*row) from None
    except Exception as e:
        conn.execute(insert, [*values, "failed", str(e)])
        conn.commit()
        raise
    conn.commit()
    return file_id


def _load_sheet(conn, file_id: int, s: SheetData) -> None:
    digest = reader.content_hash(s.rows)
    sheet_id = conn.execute(
        """INSERT INTO staging.import_sheet
               (file_id, sheet_no, sheet_name, content_hash, cells_in_file, cells_blank, merged_ranges, status)
           VALUES (%s, %s, %s, %s, %s, %s, %s, 'loading') RETURNING id""",
        [file_id, s.no, s.name, digest, s.cells, s.blank, Jsonb(s.merged)]).fetchone()[0]
    with conn.cursor() as cur, cur.copy("COPY staging.import_row (sheet_id, row_no, cells, indents) FROM STDIN") as copy:
        for n, cells in s.rows.items():
            copy.write_row([sheet_id, n, _cells_json(cells), json.dumps(s.indents[n]) if n in s.indents else None])
    back = read_rows(conn, sheet_id)
    errors = s.errors[:20]
    if back.cells != s.cells or reader.content_hash(back.rows) != digest:
        errors = [f"записано {back.cells} ячеек из {s.cells} или значения отличаются от файла", *errors]
    conn.execute("UPDATE staging.import_sheet SET cells_loaded = %s, status = %s, error = %s WHERE id = %s",
                 [back.cells, "failed" if errors else "verified", "; ".join(errors) or None, sheet_id])


def read_rows(conn, sheet_id: int, limit: int | None = None) -> SheetData:
    """Лист из временных таблиц, при limit только первые строки."""
    no, name, merged, blank = conn.execute(
        "SELECT sheet_no, sheet_name, merged_ranges, cells_blank FROM staging.import_sheet WHERE id = %s",
        [sheet_id]).fetchone()
    s = SheetData(no, name, merged=merged, blank=blank)
    for n, cells, indents in conn.execute(
            """SELECT row_no, cells, indents FROM staging.import_row
               WHERE sheet_id = %s AND (%s::int IS NULL OR row_no <= %s) ORDER BY row_no""", [sheet_id, limit, limit]):
        s.rows[n] = {k: Decimal(v) if isinstance(v, int) else v for k, v in cells.items()}
        s.cells += len(cells)
        if indents:
            s.indents[n] = indents
    return s


def cleanup(conn, days: int = 90) -> int:
    """Удаляет строки обработанных листов. Записи о файлах и листах остаются."""
    n = conn.execute("""DELETE FROM staging.import_row r USING staging.import_sheet s
                        WHERE s.id = r.sheet_id AND s.status IN ('done', 'duplicate')
                          AND s.processed_at < now() - make_interval(days => %s)""", [days]).rowcount
    conn.commit()
    return n
