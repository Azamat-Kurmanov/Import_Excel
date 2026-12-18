"""Подписи, периоды и значения ячеек. Без обращения к базе."""
import calendar
import re
from datetime import date
from decimal import Decimal

_FOOTNOTE = re.compile(r"(?:\s*\*+|(?<=[^\W\d_])\d{1,2}|(?:(?<=[^\W\d_])|(?<=[\s.*]))\d{1,2}\))$")


def label(text: str) -> str:
    """Подпись для сравнения: без сносок, переносов, лишних пробелов и регистра."""
    t = re.sub(r"(?<=[а-яәіңғүұқөһ])-\s*(?=[а-яәіңғүұқөһ])", "", str(text))  # «Строитель-ство»
    t = re.sub(r"\s+", " ", t).strip()
    while (cut := _FOOTNOTE.sub("", t).strip()) != t:
        t = cut
    t = re.sub(r"\bг\. (?=\w)", "г.", t.lower().replace("ё", "е"))
    return t.rstrip(":").strip()


_MONTHS = ["январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август", "сентябр", "октябр", "ноябр", "декабр"]
_M = r"(январ|феврал|март|апрел|ма|июн|июл|август|сентябр|октябр|ноябр|декабр)(?:ь|я|ю|е|а|у|й)?"
_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4}


def _span(year, first, last):
    return date(year, first, 1), date(year, last, calendar.monthrange(year, last)[1])


def _day(year, month, day):
    try:
        return (date(year, month, day),) * 2
    except ValueError:
        return None


def period(text: str, year: int | None = None) -> tuple[date, date] | None:
    """Первый и последний день периода. Для данных на дату они равны."""
    t = re.sub(r"\s+", " ", str(text)).strip().lower().replace("і", "i").replace("*", "")
    t = re.sub(r"^((?:19|20)\d\d)\d\)", r"\1", t)           # «20211)»
    t = re.sub(r"(?<=[\sа-я.])(?:\d{1,2}\) ?)+$|(?<=года)\d$", "", t).strip()   # «2021 год 2)»
    t = re.sub(r"^ифо, ", "", t)
    t = re.sub(rf"({_M}(?: ?- ?{_M})?\b.*?) к {_M}.*$", r"\1", t)  # «… к январю-ноябрю 2024г., %»

    if m := re.fullmatch(r"(\d\d)\.(\d\d)\.(\d{4}|\d\d)", t):
        return _day(int(m[3]) + (2000 if len(m[3]) == 2 else 0), int(m[2]), int(m[1]))
    if m := re.fullmatch(r"(\d\d)\.(\d\d)", t):
        return _span(2000 + int(m[2]), int(m[1]), int(m[1])) if 1 <= int(m[1]) <= 12 else None

    years = re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", t)
    if len(years) > 1:
        return None
    if years:
        year = int(years[0])
        t = re.sub(rf"{year} ?(?:год[а]?|г\.?)?(?![а-я])", " ", t)
    if year is None:
        return None
    t = re.sub(r"\s+", " ", t).strip(" ,")
    if t in ("", "год", "за"):
        return _span(year, 1, 12) if years or t == "год" else None
    if m := re.fullmatch(r"(?:на )?(\d{1,2}) " + _M, t):
        return _day(year, _MONTHS.index(m[2]) + 1, int(m[1]))
    t = t.removeprefix("за ")
    if m := re.fullmatch(r"([1-4]|iv|i{1,3})(?: ?(?:квартал|кв\.?))?", t):
        if m[1].isdigit() and m[0] == m[1]:
            return None
        q = _ROMAN.get(m[1]) or int(m[1])
        return _span(year, q * 3 - 2, q * 3)
    if re.fullmatch(r"(?:1|i) полугодие", t):
        return _span(year, 1, 6)
    if t == "9 месяцев":
        return _span(year, 1, 9)
    if m := re.fullmatch(rf"{_M} ?- ?{_M}", t):
        first, last = _MONTHS.index(m[1]) + 1, _MONTHS.index(m[2]) + 1
        return _span(year, first, last) if first <= last else None
    if m := re.fullmatch(_M, t):
        return _span(year, *[_MONTHS.index(m[1]) + 1] * 2)
    return None


_NUMBER = re.compile(r"([-−–]?) ?(\d+|\d{1,3}(?: \d{3})+)(?:[.,](\d+))?")


def value(raw) -> tuple[Decimal | None, str | None] | None:
    """(число, отметка) или None, если в ячейке не значение."""
    if isinstance(raw, Decimal):
        return raw, None
    t = re.sub(r"\s+", " ", str(raw)).strip()
    if t in ("-", "–", "−"):
        return None, "-"
    if t in ("...", "…"):
        return None, "..."
    if m := _NUMBER.fullmatch(t):
        return Decimal(("-" if m[1] else "") + m[2].replace(" ", "") + (f".{m[3]}" if m[3] else "")), None
    return None
