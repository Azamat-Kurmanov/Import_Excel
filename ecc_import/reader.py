"""Чтение книги Excel без изменения значений."""
import hashlib
import json
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter


class BadFile(Exception):
    pass


@dataclass
class SheetData:
    no: int
    name: str
    rows: dict[int, dict[str, str | Decimal]] = field(default_factory=dict)
    indents: dict[int, dict[str, int]] = field(default_factory=dict)
    merged: list[str] = field(default_factory=list)
    cells: int = 0
    blank: int = 0
    errors: list[str] = field(default_factory=list)


def _convert(v) -> str | Decimal:
    if isinstance(v, bool):
        return str(v).upper()
    if isinstance(v, (int, float)):
        return Decimal(repr(v))
    if isinstance(v, (datetime, date, time)):
        return v.isoformat()
    if isinstance(v, timedelta):
        return str(v)
    return v


def _has_formulas(path: Path) -> bool:
    with zipfile.ZipFile(path) as z:
        return any(b"<f>" in (xml := z.read(n)) or b"<f " in xml
                   for n in z.namelist() if n.startswith("xl/worksheets/") and n.endswith(".xml"))


def read_sheets(path: Path) -> Iterator[SheetData]:
    try:
        book = openpyxl.load_workbook(path, data_only=True)
        formulas = openpyxl.load_workbook(path) if _has_formulas(path) else None
    except Exception as e:  # openpyxl бросает разные исключения на повреждённых книгах
        raise BadFile(f"{Path(path).name}: не удалось прочитать как книгу .xlsx ({e})") from e
    for no, ws in enumerate(book.worksheets, 1):
        s = SheetData(no, ws.title)
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if v is None:
                    if formulas and formulas[ws.title][c.coordinate].data_type == "f":
                        s.errors.append(f"{c.coordinate}: формула без сохранённого значения")
                    continue
                if isinstance(v, str) and not v.strip():
                    s.blank += 1
                    continue
                col = get_column_letter(c.column)
                s.rows.setdefault(c.row, {})[col] = _convert(v)
                s.cells += 1
                if c.alignment.indent:
                    s.indents.setdefault(c.row, {})[col] = int(c.alignment.indent)
        last_row = max(s.rows, default=0)
        last_col = max((openpyxl.utils.column_index_from_string(k) for r in s.rows.values() for k in r), default=0)
        s.merged = sorted(str(m) for m in ws.merged_cells.ranges if m.min_row <= last_row and m.min_col <= last_col)
        yield s


def content_hash(rows: dict[int, dict[str, str | Decimal]]) -> str:
    h = hashlib.sha256()
    for n in sorted(rows):
        for col, v in sorted(rows[n].items()):
            kind, text = ("n", str(v.normalize() + 0)) if isinstance(v, Decimal) else ("s", v)
            h.update(json.dumps([n, col, kind, text], ensure_ascii=False).encode())
    return h.hexdigest()
