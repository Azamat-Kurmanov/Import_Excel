"""Подбор описания листа и разбор листа по описанию. Без обращения к базе.

Формат правил описан в docs/superpowers/plans/2026-12-17-excel-import-db.md.
"""
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Protocol

from openpyxl.utils import column_index_from_string as col_no
from openpyxl.utils import get_column_letter as col_name
from openpyxl.utils import range_boundaries

from . import normalize
from .reader import SheetData


class Lookup(Protocol):
    def find(self, axis: str, text: str, by: str = "label", scheme: list[str] | None = None) -> str | None: ...


@dataclass
class Cell:
    ref: str
    axes: dict[str, str | tuple[date, date]]
    amount: Decimal | None
    mark: str | None


@dataclass
class Note:
    ref: str
    axes: dict
    amount: Decimal | None
    text: str | None


@dataclass
class Problem:
    ref: str
    kind: str  # unknown_label, bad_value, bad_period
    text: str


@dataclass
class Parsed:
    cells: list[Cell] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    new_items: list[tuple[str, str, str]] = field(default_factory=list)  # классификатор, код, имя


def matches(sheet: SheetData, templates: list[dict]) -> list[str]:
    """Коды описаний, признаки которых нашлись в первых 8 строках листа."""
    text = " | ".join(normalize.label(v) for n in sorted(sheet.rows) if n <= 8 for v in sheet.rows[n].values())

    def has(s):
        return normalize.label(s) in text
    return [t["code"] for t in templates
            if all(map(has, (sig := t["signature"]).get("all", [])))
            and (not sig.get("any") or any(map(has, sig["any"])))
            and not any(map(has, sig.get("none", [])))]


def parse(sheet: SheetData, rules: dict, lookup: Lookup, release: date | None = None) -> Parsed:
    """release: дата публикации, нужна только листам без даты (period = release_year_start)"""
    return _Parser(sheet, rules, lookup, release).run()


_SHIFTS = {  # признак вместо оси: как получить период значения из периода шапки или строки
    "cumulative": lambda a, b: (a.replace(month=1, day=1), b),
    "previous_year": lambda a, b: (date(a.year - 1, 1, 1), date(a.year - 1, 12, 31)),
    "year_end": lambda a, b: (b, b),
}


def _labels(d: dict | None) -> dict[str, dict]:
    return {normalize.label(k): v for k, v in (d or {}).items()}


class _Parser:
    def __init__(self, sheet, rules, lookup, release):
        self.sheet, self.rules, self.lookup, self.release = sheet, rules, lookup, release
        self.out = Parsed()
        self.base: dict = {}
        self.years: dict[int, int] = {}  # последний год для осей с carry_year

    def problem(self, ref, kind, text):
        self.out.problems.append(Problem(ref, kind, text))

    def run(self) -> Parsed:
        rows = self.sheet.rows
        self.base = dict(self.rules.get("constants", {}))
        if self.base.get("period") == "release_year_start":
            self.base["period"] = (date(self.release.year, 1, 1),) * 2
        elif "period" in self.base:
            self.base["period"] = normalize.period(self.base["period"])
        self.read_cells(self.rules.get("cells", []), 1, self.base)

        last = max(rows, default=0)
        if stop := self.rules.get("stop"):
            for n in sorted(rows):
                if re.match(stop, normalize.label(next(iter(rows[n].values())))):
                    first_col = min(col_no(b["first_col"]) for b in self.rules["blocks"])
                    self.forbid_numbers(range(n, last + 1), first_col)
                    last = n - 1
                    break

        starts = []
        for block in self.rules["blocks"]:
            if start := block.get("start"):
                starts += [(n, block) for n in sorted(rows) if n <= last and any(
                    re.fullmatch(start["regex"], normalize.label(v)) for c, v in rows[n].items() if start["col"] in (c, "*"))]
            else:
                starts.append((1, block))
        starts.sort(key=lambda x: x[0])
        if not starts:
            self.problem("A1", "unknown_label", "не найдено начало таблицы")
            return self.out
        self.forbid_numbers(range(1, starts[0][0]), col_no(starts[0][1]["first_col"]))
        for i, (top, block) in enumerate(starts):
            self.read_block(block, top, starts[i + 1][0] - 1 if i + 1 < len(starts) else last)
        return self.out

    def forbid_numbers(self, numbers, first_col):
        """Число вне описанной области означает, что описание листа неполное."""
        for n in numbers:
            for col, v in self.sheet.rows.get(n, {}).items():
                if isinstance(v, Decimal) and col_no(col) >= first_col:
                    self.problem(f"{col}{n}", "bad_value", f"число {v} вне описанной таблицы")

    def read_cells(self, specs, top, axes):
        for spec in specs:
            col, row = re.fullmatch(r"([A-Z]+)(\d+)", spec["cell"]).groups()
            row = int(row) + top - 1
            text = " ".join(str(self.sheet.rows.get(row, {}).get(col, "")).split())
            if regex := spec.get("regex"):
                text = m[0] if (m := re.search(regex, text)) else ""
            axes.update(self.resolve(f"{col}{row}", text, _labels(spec.get("labels")), [spec] if "axis" in spec else []))

    def find(self, spec, text):
        if spec["axis"] != "period":
            return self.lookup.find(spec["axis"], text, spec.get("by", "label"), spec.get("scheme"))
        year = self.years.get(id(spec)) if spec.get("carry_year") or "year_cell" in spec else None
        found = normalize.period(text, year)
        if found:
            self.years[id(spec)] = found[0].year
        return found

    def resolve(self, ref, text, labels, specs) -> dict:
        """Подпись → оси: сначала словарь labels, затем справочники по порядку."""
        text = str(text)
        if (key := normalize.label(text)) in labels:
            return labels[key]
        for spec in specs:
            if (found := self.find(spec, text)) is not None:
                return {spec["axis"]: found}
        only_period = specs and all(s["axis"] == "period" for s in specs)
        self.problem(ref, "bad_period" if only_period else "unknown_label", " ".join(text.split()) or "пусто")
        return {}

    # --- шапка ---

    def header(self, block, top, cols) -> dict[int, dict]:
        rows = [top + n - 1 for n in block.get("header_rows", [])]
        texts = {(r, col_no(c)): v for r in rows for c, v in self.sheet.rows.get(r, {}).items()}
        for m in self.sheet.merged:
            c1, r1, c2, r2 = range_boundaries(m)
            if (r1, c1) in texts or r1 in rows:
                v = texts.get((r1, c1))
                if v is not None:
                    texts.update({(r, c): v for r in rows if r1 <= r <= r2 for c in range(c1, c2 + 1)})
        for n in block.get("fill_right", []):
            prev = None
            for c in range(col_no(block["first_col"]), max(cols, default=0) + 1):
                prev = texts.setdefault((top + n - 1, c), prev) if prev is not None else texts.get((top + n - 1, c))

        labels, ignore = _labels(block.get("col_labels")), block.get("ignore")
        result = {}
        for c in sorted(cols):
            axes, rest = {}, {}
            for r in rows:
                if (v := texts.get((r, c))) is None:
                    continue
                if (key := normalize.label(v)) in labels:
                    axes.update(labels[key])
                elif not (ignore and re.fullmatch(ignore, key)):
                    rest[r] = str(v)
            specs: dict[tuple, list] = {}
            for spec in block.get("cols", []):
                specs.setdefault(tuple(top + n - 1 for n in spec["rows"]), []).append(spec)
            for spec_rows, group in specs.items():
                text = " ".join(dict.fromkeys(rest.pop(r) for r in spec_rows if r in rest))
                if text or not all(s["axis"] in axes for s in group):
                    axes.update(self.resolve(f"{col_name(c)}{spec_rows[0]}", text, {}, group))
            for r, v in rest.items():
                self.problem(f"{col_name(c)}{r}", "unknown_label", " ".join(v.split()))
            result[c] = axes
        return result

    # --- строки ---

    @staticmethod
    def is_repeated_header(cells, regex) -> bool:
        return bool(regex) and not any(isinstance(v, Decimal) for v in cells.values()) and bool(
            re.fullmatch(regex, normalize.label(next(iter(cells.values())))))

    def read_block(self, block, top, last):
        rows = self.sheet.rows
        self.years.clear()  # год из другой таблицы листа сюда не переносится
        first_row = top + block["first_row"] - 1
        first_col = col_no(block["first_col"])
        notes = block.get("notes")
        note_cols = {notes["amount_col"], notes["text_col"]} if notes else set()
        head = {top + n - 1 for n in [*block.get("header_rows", []), *block.get("skip_rows", [])]}
        self.forbid_numbers([n for n in range(top, first_row) if n not in head], first_col)
        data_rows = [n for n in sorted(rows) if first_row <= n <= last and n not in head
                     and not self.is_repeated_header(rows[n], block.get("skip"))]

        base = {**self.base, **block.get("constants", {})}
        self.read_cells(block.get("cells", []), top, base)
        used = {col_no(c) for n in data_rows for c in rows[n] if c not in note_cols}
        for spec in block.get("cols", []):
            if cell := spec.get("year_cell"):
                col, row = re.fullmatch(r"([A-Z]+)(\d+)", cell).groups()
                found = normalize.period(str(rows.get(int(row) + top - 1, {}).get(col, "")))
                if found:
                    self.years[id(spec)] = found[0].year
        header = self.header(block, top, {c for c in used if c >= first_col})

        specs = block.get("rows", [])
        labels, ignore, sticky = _labels(block.get("labels")), block.get("ignore"), block.get("mode") == "sticky"
        paths = {id(s): _Path(s) for s in specs if s.get("by") == "path"}
        state: dict = {}
        note_key = None
        for n in data_rows:
            cells = rows[n]
            values = {c: v for c, v in cells.items() if col_no(c) >= first_col and c not in note_cols}
            row: dict = {}      # только для этой строки
            seen: dict = {}     # всё, что задано в этой строке
            label_cols = [c for c in cells if col_no(c) < first_col]
            consumed = set()
            before = len(self.out.problems)

            def assign(ref, axes, keep, resets=()):
                for axis in resets:
                    state[axis] = None
                    for s in specs:
                        if s["axis"] == axis and id(s) in paths:
                            paths[id(s)].clear()
                for axis, v in axes.items():
                    if isinstance(v, dict):  # {"level": n}: вернуться к верхним n уровням статьи
                        path = next(paths[id(s)] for s in specs if s["axis"] == axis)
                        row[axis] = path.up(v["level"])
                        continue
                    if seen.setdefault(axis, v) != v:
                        self.problem(ref, "unknown_label", f"код и подпись не совпадают: {seen[axis]} и {v}")
                    (state if keep else row)[axis] = v
                    if keep:
                        row.pop(axis, None)

            for c in label_cols:
                key, text, ref = normalize.label(cells[c]), str(cells[c]), f"{c}{n}"
                if ignore and re.fullmatch(ignore, key):
                    consumed.add(c)
                elif key in labels:
                    assign(ref, labels[key], sticky)
                    consumed.add(c)
                else:
                    for s in specs:
                        if s.get("col") == c and (found := self.find(s, text)) is not None:
                            assign(ref, {s["axis"]: found}, s.get("carry"), s.get("resets", ()))
                            consumed.add(c)
                            break
            for s in specs:
                if id(s) in paths and not (s["name_col"] in consumed and not any(c in cells for c in s["cols"])):
                    if item := paths[id(s)].read(cells):
                        row[s["axis"]] = item[0]
                        if s["cols"][0] in cells:
                            state.update(dict.fromkeys(s.get("top_resets", ())))
                        self.out.new_items.append((s["axis"], *item))
                        consumed.add(s["name_col"])
                    consumed.update(s["cols"])
            consumed.update(s["name_col"] for s in specs if "name_col" in s and s.get("by") != "path")
            for c in label_cols:
                if c not in consumed:
                    period_only = (own := [s for s in specs if s.get("col") == c]) and all(s["axis"] == "period" for s in own)
                    self.problem(f"{c}{n}", "bad_period" if period_only else "unknown_label", " ".join(str(cells[c]).split()))

            if (heads := block.get("headings")) and label_cols and re.fullmatch(heads, normalize.label(cells[label_cols[0]])):
                for c, v in values.items():
                    if v != 0:
                        self.problem(f"{c}{n}", "bad_value", f"число {v} в строке-заголовке")
                continue
            axes = {**state, **row}
            if values and len(self.out.problems) == before:
                if not label_cols:
                    self.problem(f"A{n}", "unknown_label", "строка с числами без подписи")
                for s in specs:
                    if s["axis"] not in axes and s["axis"] not in base and id(s) not in paths:
                        self.problem(f"{s.get('col', 'A')}{n}", "unknown_label", f"в строке не определена ось {s['axis']}")
            for c, v in values.items():
                ref, parsed = f"{c}{n}", normalize.value(v)
                if parsed is None:
                    self.problem(ref, "bad_value", str(v)[:200])
                    continue
                full = {k: x for k, x in {**base, **header[col_no(c)], **axes}.items() if x is not None}
                for shift in _SHIFTS.keys() & full.keys():
                    del full[shift]
                    if "period" in full:
                        full["period"] = _SHIFTS[shift](*full["period"])
                self.out.cells.append(Cell(ref, full, *parsed))
            if notes:
                if label_cols:
                    note_key = {k: x for k, x in {**base, **header.get(col_no(notes["for_col"]), {}), **axes}.items()
                                if x is not None}
                self.read_note(n, cells, notes, note_key)

    def read_note(self, n, cells, notes, axes):
        amount, text = cells.get(notes["amount_col"]), cells.get(notes["text_col"])
        if amount is None and text is None:
            return
        parsed = normalize.value(amount) if amount is not None else (None, None)
        if parsed is None or axes is None:
            self.problem(f"{notes['amount_col']}{n}", "bad_value", str(amount)[:200])
            return
        ref = f"{notes['text_col'] if text is not None else notes['amount_col']}{n}"
        self.out.notes.append(Note(ref, axes, parsed[0], str(text).strip() if text is not None else None))


class _Path:
    """Код статьи из нескольких столбцов: раздел/код/код."""

    def __init__(self, spec):
        self.cols, self.name_col, self.sections = spec["cols"], spec["name_col"], spec.get("section")
        self.section: list[str] = []
        self.clear()

    def clear(self):
        self.codes: list[str | None] = [None] * len(self.cols)

    def up(self, level) -> str | None:
        self.codes[level:] = [None] * (len(self.codes) - level)
        return "/".join(filter(None, self.codes)) or None

    def read(self, cells) -> tuple[str, str] | None:
        name = " ".join(str(cells.get(self.name_col, "")).split())
        given = {i: str(cells[c]).strip() for i, c in enumerate(self.cols) if c in cells}
        if given:
            first = min(given)
            self.codes[first:] = [None] * (len(self.codes) - first)
            for i, code in given.items():
                self.codes[i] = code
        elif name and self.sections:
            roman = re.match(r"([IVX]+)\.", name)
            self.section = [roman[1]] if roman else [*self.section[:1], name]
            self.clear()
        else:
            return None
        path = "/".join([*self.section, *filter(None, self.codes)])
        return path, name or path
