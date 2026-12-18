"""Ручной запуск любой команды из PyCharm или консоли Python.

Каждый метод делает то же, что одноимённая команда `python -m ecc_import ...`, и печатает тот же результат.
Нужные строки внизу файла раскомментируйте и запустите файл.
"""
import os
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # чтобы ecc_import находился при запуске из папки main
os.chdir(ROOT)  # пути вида files/... и out/... считаются от папки проекта

from ecc_import import cli, db  # noqa: E402


class Importer:
    @staticmethod
    def _run(func, **args):
        with db.connect() as conn:
            func(conn, SimpleNamespace(**args))

    def init(self):
        """Создать таблицы, загрузить или обновить справочники и описания."""
        self._run(cli._init)

    def load(self, file: str, release_date: date | None = None):
        """Загрузить файл во временные таблицы. Без даты публикации берётся сегодняшняя."""
        self._run(cli._load, file=file, date=release_date)

    def work(self, once: bool = True):
        """Перенести листы из очереди в основные таблицы. once=False: работать постоянно, до Ctrl+C."""
        self._run(cli._work, once=once)

    def verify(self, file_id: int | None = None):
        """Проверить файл, по умолчанию последний загруженный."""
        self._run(cli._verify, file_id=file_id)

    def status(self, file_id: int | None = None):
        """Список файлов или листы одного файла."""
        self._run(cli._status, file_id=file_id)

    def issues(self, sheet_id: int):
        """Замечания по листу."""
        self._run(cli._issues, sheet_id=sheet_id)

    def errors(self, out: str | None = None):
        """Выгрузить core.import_issue в Excel, по умолчанию errors/Errors.xlsx."""
        self._run(cli._errors, out=out)

    def requeue(self, sheet_id: int):
        """Обработать лист повторно."""
        self._run(cli._requeue, sheet_id=sheet_id)

    def report(self, code: str, out: str, first: int | None = None, last: int | None = None):
        """Сохранить отчёт в Excel, first и last ограничивают годы."""
        self._run(cli._report, code=code, out=out, first=first, last=last)

    def cleanup(self):
        """Удалить временные строки старше 90 дней."""
        self._run(cli._cleanup)


if __name__ == "__main__":
    # Уберите «# » у нужных строк и запустите файл (Run 'main'). Строки идут сверху вниз.
    # Порядок: 1 → 2 → (исправить файл, снова 1 и 2) → 3 → 4 → 5.
    app = Importer()

    # ── 0. Один раз: создать таблицы, загрузить справочники и описания ──
    # app.init()

    # ── 1. Загрузить файл; дата — дата публикации ──
    # app.load("files/IMPORT_TABLES_WITH_SHEETS.xlsx", date(2026, 12, 17))

    # ── 2. Проверить файл, показать ошибки; числа не пишет ──
    # app.verify()

    # ── 3. Перенести числа в основные таблицы ──
    # app.work()

    # ── 4. Результат ──
    app.status()        # все файлы
    # app.status(1)     # листы файла № 1
    # app.issues(2)     # ошибки листа № 2

    # ── 5. Ошибки в errors/Errors.xlsx ──
    # app.errors()

    # ── При необходимости ──
    # app.requeue(2)                                                       # перенести лист № 2 заново
    # app.report("bop_standard", "out/bop_standard.xlsx", 2020, 2026)      # отчёт за 2020–2026
    # app.cleanup()                                                        # очистить старые временные строки
