import pytest
from psycopg.conninfo import conninfo_to_dict

from ecc_import import db

NAMES = ["HOST", "PORT", "NAME", "USER", "PASSWORD"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    for n in NAMES:
        monkeypatch.delenv(f"DB_{n}", raising=False)
    monkeypatch.setattr(db, "ENV_FILE", tmp_path / ".env")
    return tmp_path / ".env"


def test_connection_from_env_file(env):
    env.write_text("# база\nDB_HOST=db.local\nexport DB_PORT=5433\n\nDB_NAME = ecc\nDB_USER='import'\nDB_PASSWORD=\"p@ s#1='x\"\n")
    assert conninfo_to_dict(db.conninfo()) == {
        "host": "db.local", "port": "5433", "dbname": "ecc", "user": "import", "password": "p@ s#1='x"}


def test_environment_wins_over_file(env, monkeypatch):
    env.write_text("DB_HOST=a\nDB_PORT=1\nDB_NAME=n\nDB_USER=u\nDB_PASSWORD=p\n")
    monkeypatch.setenv("DB_HOST", "b")
    assert conninfo_to_dict(db.conninfo())["host"] == "b"


def test_missing_settings_are_named(env):
    env.write_text("DB_HOST=a\nDB_PORT=\nDB_NAME=n\nDB_USER=u\n")
    with pytest.raises(db.ConfigError, match=r"\.env.*DB_PORT, DB_PASSWORD"):
        db.conninfo()


def test_no_file(env):
    with pytest.raises(db.ConfigError, match="DB_HOST"):
        db.conninfo()
