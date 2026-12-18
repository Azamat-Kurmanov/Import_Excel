import uuid
from datetime import date
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from ecc_import import db, staging, worker

ROOT = Path(__file__).resolve().parent.parent
SEEDS = ROOT / "db" / "seeds"
SOURCE = ROOT / "files" / "IMPORT_TABLES_WITH_SHEETS.xlsx"
RELEASE = date(2026, 12, 17)
TEST_URL = db.conninfo("TEST_DB")  # отдельный сервер: тесты создают и удаляют свои базы


def _url(name):
    return psycopg.conninfo.make_conninfo(TEST_URL, dbname=name)


def _admin(command, *names):
    with psycopg.connect(TEST_URL, autocommit=True) as admin:
        admin.execute(sql.SQL(command).format(*map(sql.Identifier, names)))


@pytest.fixture(scope="session")
def template_db():
    """Готовая база со схемой и справочниками, из неё копируются базы тестов."""
    name = f"ecc_t_{uuid.uuid4().hex[:8]}"
    _admin("CREATE DATABASE {}", name)
    with db.connect(_url(name)) as conn:
        db.init_schema(conn)
        db.load_seeds(conn, SEEDS)
    yield name
    _admin("DROP DATABASE {} WITH (FORCE)", name)


@pytest.fixture
def tmp_db_url(template_db):
    name = f"ecc_t_{uuid.uuid4().hex[:8]}"
    _admin("CREATE DATABASE {} TEMPLATE {}", name, template_db)
    yield _url(name)
    _admin("DROP DATABASE {} WITH (FORCE)", name)


@pytest.fixture
def conn(tmp_db_url):
    with db.connect(tmp_db_url) as c:
        yield c
        c.rollback()


@pytest.fixture(scope="session")
def loaded_url(template_db, tmp_path_factory):
    """Настоящий файл, загруженный и обработанный целиком. Один раз на все тесты."""
    name = f"ecc_t_{uuid.uuid4().hex[:8]}"
    _admin("CREATE DATABASE {} TEMPLATE {}", name, template_db)
    with db.connect(_url(name)) as c:
        db.load_templates(c, ROOT / "templates")
        staging.load_file(c, SOURCE, RELEASE, storage=tmp_path_factory.mktemp("storage"))
        worker.run(c, once=True)
    yield _url(name)
    _admin("DROP DATABASE {} WITH (FORCE)", name)


@pytest.fixture(scope="session")
def loaded(loaded_url):
    with db.connect(loaded_url) as c:
        yield c
