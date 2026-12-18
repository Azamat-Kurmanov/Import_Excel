from datetime import date

import openpyxl
import pytest

from books import make_book
from ecc_import import cli, db

GRP = {"A1": 1, "B1": "Валовая добавленная стоимость по видам экономической деятельности", "A3": "КАТО коды",
       "C3": "Валовой региональный продукт", "C4": "Валовой региональный продукт", "D3": "Валовая добавленная стоимость",
       "D4": "Информация и связь", "E3": "Чистые налоги на продукты и импорт", "A5": 35, "B5": "Карагандинская",
       "B6": "2024 год", "C6": 10.5, "D6": 4, "E6": 1}


@pytest.fixture
def run(tmp_db_url, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(db, "conninfo", lambda prefix="DB": tmp_db_url)
    monkeypatch.setattr(cli, "STORAGE", tmp_path / "storage")
    monkeypatch.setattr(cli, "ERRORS", tmp_path / "errors" / "Errors.xlsx")
    monkeypatch.chdir(tmp_path)

    def call(*args):
        code = cli.main([str(a) for a in args])
        return code, "".join(capsys.readouterr())
    assert call("init")[0] == 0
    return call


def test_load_work_status_report(run, tmp_path):
    book = make_book(tmp_path / "f.xlsx", ("ВРП", GRP), ("Неясный", {"A1": "текст"}))
    assert run("load", book, "--date", "2026-03-01")[0] == 0
    assert run("work", "--once")[0] == 0
    code, text = run("status")
    assert code == 0 and "f.xlsx" in text and "01.03.2026" in text and "done: 1" in text and "needs_template: 1" in text
    code, text = run("status", 1)
    assert code == 0 and "Неясный" in text and "needs_template" in text and "нет описания" in text
    assert run("report", "grp_by_activity", "--out", tmp_path / "r.xlsx")[0] == 0
    values = [c.value for r in openpyxl.load_workbook(tmp_path / "r.xlsx").active.iter_rows() for c in r]
    assert 10.5 in values and "Карагандинская" in values


def test_report_period_limits(run, tmp_path):
    run("load", make_book(tmp_path / "f.xlsx", ("ВРП", {**GRP, "B7": "2025 год", "C7": 77})))
    run("work", "--once")
    run("report", "grp_by_activity", "--out", tmp_path / "r.xlsx", "--from", 2025, "--to", 2025)
    values = [c.value for r in openpyxl.load_workbook(tmp_path / "r.xlsx").active.iter_rows() for c in r]
    assert 77 in values and 10.5 not in values


def test_duplicate_file_message(run, tmp_path):
    book = make_book(tmp_path / "f.xlsx", ("ВРП", GRP))
    run("load", book)
    code, text = run("load", book)
    assert code == 1 and "уже загружен: № 1" in text and f"{date.today():%d.%m.%Y}" in text


def test_issues_and_requeue(run, tmp_path):
    run("load", make_book(tmp_path / "f.xlsx", ("ВРП", {**GRP, "A5": 999, "B5": "Арка"})))
    run("work", "--once")
    code, text = run("issues", 1)
    assert code == 0 and "A5" in text and "Арка" in text
    assert run("requeue", 1)[0] == 0
    assert "queued" in run("status", 1)[1]


def test_work_prints_errors_and_verify_clears_them(run, tmp_path):
    run("load", make_book(tmp_path / "f.xlsx", ("ВРП", {**GRP, "C6": "примерно 10"})))
    text = run("work", "--once")[1]
    assert "Новые ошибки: 1" in text and "Лист 1. ВРП" in text and "C6" in text and "примерно 10" in text
    assert "Остались ошибки: 1" in run("verify")[1]
    run("load", make_book(tmp_path / "g.xlsx", ("ВРП", GRP)))
    code, text = run("verify")
    assert code == 0 and "Исправлено, убрано из таблицы ошибок: 1" in text and "Ошибок нет" in text


@pytest.mark.parametrize("args, message", [
    (("load", "нет.xlsx"), "нет.xlsx"), (("report", "nope", "--out", "r.xlsx"), "nope"),
    (("requeue", 7), "Лист 7 не найден"), (("status", 7), "Файл 7 не найден")])
def test_errors_are_readable(run, args, message):
    code, text = run(*args)
    assert code == 1 and message in text and "Traceback" not in text


def test_init_twice(run):
    assert run("init")[0] == 0


def test_missing_env(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(db, "ENV_FILE", tmp_path / ".env")
    for n in ("HOST", "PORT", "NAME", "USER", "PASSWORD"):
        monkeypatch.delenv(f"DB_{n}", raising=False)
    assert cli.main(["status"]) == 1
    assert "DB_HOST" in capsys.readouterr().err


def test_errors_to_excel(run, tmp_path):
    run("load", make_book(tmp_path / "f.xlsx", ("ВРП", {**GRP, "C6": "примерно 10"})))
    run("work", "--once")
    code, text = run("errors")
    assert code == 0 and "errors/Errors.xlsx: ошибок 1" in text
    rows = list(openpyxl.load_workbook(tmp_path / "errors" / "Errors.xlsx").active.values)
    assert rows[0][8] == "Описание" and rows[1][2] == "f.xlsx" and rows[1][6] == "C6" and rows[1][10] == "Нет"
    run("load", make_book(tmp_path / "g.xlsx", ("ВРП", GRP)))
    run("verify")
    assert "o.xlsx: ошибок 0" in run("errors", "--out", tmp_path / "o.xlsx")[1]
