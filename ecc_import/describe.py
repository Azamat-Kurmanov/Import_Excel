"""Описания ошибок на русском языке для столбца core.import_issue.description."""
from decimal import Decimal

from . import normalize

_CODED = {"BOP_ITEM", "BUDGET_ITEM"}  # одинаковые названия у разных статей, без кода их не различить
_NOT_LOADED = "Пока ошибка не исправлена, лист не переносится в основные таблицы."
_PROBLEMS = {
    "unknown_label": "Неизвестная подпись: {}. Её нет в справочнике, поэтому непонятно, к чему относятся числа рядом. ",
    "bad_value": "Значение не читается: {}. Здесь ожидается число. ",
    "bad_period": "Период не распознан: {}. Непонятно, к какому времени относятся числа. ",
}


class Names:
    """Названия из справочников по их номерам."""

    def __init__(self, conn):
        self.names = {(t, i): n for t in ("indicator", "unit", "region", "activity", "period")
                      for i, n in conn.execute(f"SELECT id, name FROM core.{t}")}
        self.items = {i: (cl, code, name, kind) for i, cl, code, name, kind in conn.execute(
            """SELECT i.id, c.code, i.code, i.name, c.name FROM core.classifier_item i
               JOIN core.classifier c ON c.id = i.classifier_id""")}

    def subject(self, key) -> str:
        """key: (ряд, период) из store.resolve"""
        (_, indicator, unit, region, activity, items), period = key
        parts = [f"Показатель: {self.names['indicator', indicator]}", f"регион: {self.names['region', region]}"]
        if activity:
            parts.append(f"отрасль: {self.names['activity', activity]}")
        for _, item in items:
            cl, code, name, kind = self.items[item]
            parts.append(f"{kind[0].lower()}{kind[1:]}: {name}" + (f" (код {code})" if cl in _CODED else ""))
        parts += [f"период: {self.names['period', period]}", f"единица: {self.names['unit', unit]}"]
        return "; ".join(parts) + "."


def number(amount, mark) -> str:
    return f"«{mark}»" if amount is None else f"{amount:f}"


def conflict(subject: str, here: tuple, there: tuple, main: str, labels: tuple = (None, None)) -> str:
    """here, there: (лист, ячейка, число, отметка); main: лист, число которого берётся при переносе"""
    text = (f"Расхождение между листами. {subject} Лист «{here[0]}», ячейка {here[1]}: {number(*here[2:])}. "
            f"Лист «{there[0]}», ячейка {there[1]}: {number(*there[2:])}. ")
    a, b = here[2], there[2]
    if a is None or b is None:
        text += "На одном листе стоит число, на другом отметка. " if (a is None) != (b is None) else "Отметки разные. "
    else:
        text += f"Разница {(d := abs(a - b)).normalize():f}"
        if b:
            share = d / abs(b) * 100
            text += f" ({share.quantize(Decimal('0.01')).normalize():f} %)" if share >= Decimal("0.01") else " (меньше 0.01 %)"
        text += ". "
    if all(labels) and normalize.label(labels[0]) != normalize.label(labels[1]):
        text += (f"Строки названы по-разному: «{labels[0]}» и «{labels[1]}», но код в файле у них один. "
                 "Причина ошибки: листы сравниваются по коду, под одним кодом числа должны совпадать. "
                 "Проверьте и числа, и код. ")
    else:
        text += "Причина ошибки: один показатель за один период указан на двух листах, и числа должны совпадать. "
    return (text + f"При переносе берётся число листа «{main}», он главнее.")


def outdated(subject: str, here: tuple, there: tuple, release) -> str:
    return (f"Число не записано: в базе есть число с более поздней датой публикации {release:%d.%m.%Y}. {subject} "
            f"Лист «{here[0]}», ячейка {here[1]}: {number(*here[2:])}. "
            f"В базе: {number(*there[2:])}, лист «{there[0]}», ячейка {there[1]}.")


def problem(kind: str, ref: str | None, text: str) -> str:
    """Ошибка чтения ячейки или всего листа."""
    return (_PROBLEMS[kind].format(text) if ref else f"Лист не прочитан: {text.rstrip('.')}. ") + _NOT_LOADED
