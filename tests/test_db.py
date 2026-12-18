import pytest

from conftest import SEEDS
from ecc_import import db

TABLES = ["source", "unit", "region", "activity", "classifier", "classifier_item", "indicator"]


def counts(conn):
    return {t: conn.execute(f"SELECT count(*) FROM core.{t}").fetchone()[0] for t in TABLES}


def test_schema_tables(conn):
    assert conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname IN ('core', 'staging')").fetchone()[0] == 19


def test_everything_described(conn):
    missing = conn.execute("""
        WITH t AS (SELECT c.oid, c.oid::regclass::text AS name FROM pg_class c
                   WHERE c.relkind = 'r' AND c.relnamespace IN ('core'::regnamespace, 'staging'::regnamespace)),
        o AS (SELECT nspname AS name, obj_description(oid, 'pg_namespace') AS d FROM pg_namespace
              WHERE nspname IN ('core', 'staging')
              UNION ALL SELECT name, obj_description(oid, 'pg_class') FROM t
              UNION ALL SELECT t.name || '.' || a.attname, col_description(t.oid, a.attnum)
              FROM t JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum > 0 AND NOT a.attisdropped)
        SELECT name FROM o WHERE d IS NULL OR d !~ '[а-яА-Я]'""").fetchall()
    assert missing == []


def test_seeds_twice(conn):
    before = counts(conn)
    db.load_seeds(conn, SEEDS)
    assert counts(conn) == before
    assert all(before.values())


def test_seeds_keep_alias_added_in_database(conn):
    conn.execute("UPDATE core.region SET aliases = aliases || '{Арка}' WHERE kato = '35'")
    db.load_seeds(conn, SEEDS)
    aliases = conn.execute("SELECT aliases FROM core.region WHERE kato = '35'").fetchone()[0]
    assert "Арка" in aliases and "Карагандиская" in aliases


def test_parents_filled(conn):
    parent = conn.execute("""SELECT p.code FROM core.classifier_item i JOIN core.classifier_item p ON p.id = i.parent_id
                             WHERE i.code = 'BFPADCB_L_BP6_USD'""").fetchone()
    assert parent == ("BFPADCB_BP6_USD",)


def test_init_schema_twice(conn):
    before = counts(conn)
    db.init_schema(conn)
    assert counts(conn) == before
