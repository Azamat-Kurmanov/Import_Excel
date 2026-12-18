"""Подключение, создание схемы, загрузка справочников и описаний."""
import csv
import json
import os
from decimal import Decimal
from functools import partial
from pathlib import Path

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb, set_json_loads

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"


class ConfigError(Exception):
    pass


def _env_file() -> dict[str, str]:
    """Строки ИМЯ=значение. Значение берётся до конца строки, поэтому # в пароле допустим."""
    result = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            name, eq, value = line.strip().removeprefix("export ").partition("=")
            if eq and not name.startswith("#"):
                value = value.strip()
                if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
                    value = value[1:-1]
                result[name.strip()] = value
    return result


def conninfo(prefix: str = "DB") -> str:
    """Подключение из .env: DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD. Переменные окружения важнее файла."""
    env = {**_env_file(), **os.environ}
    names = {"host": "HOST", "port": "PORT", "dbname": "NAME", "user": "USER", "password": "PASSWORD"}
    if lost := [f"{prefix}_{n}" for n in names.values() if not env.get(f"{prefix}_{n}")]:
        raise ConfigError(f"В файле {ENV_FILE} не заполнено: {', '.join(lost)}")
    return make_conninfo(**{k: env[f"{prefix}_{n}"] for k, n in names.items()})


def connect(url: str | None = None) -> psycopg.Connection:
    """Без url подключается к базе из .env."""
    conn = psycopg.connect(url or conninfo())
    set_json_loads(partial(json.loads, parse_float=Decimal), conn)
    return conn


def init_schema(conn) -> None:
    if conn.execute("SELECT to_regclass('core.report')").fetchone()[0] is None:
        conn.execute((ROOT / "db" / "schema.sql").read_text(encoding="utf-8"))
    # базы, созданные до появления столбца
    conn.execute("ALTER TABLE core.import_issue ADD COLUMN IF NOT EXISTS description text")
    conn.execute("""COMMENT ON COLUMN core.import_issue.description IS
        'Описание ошибки на русском языке: показатель, регион, период, листы и ячейки, разница и причина'""")
    conn.commit()


# справочник: (столбцы ключа, есть ли sort_order по порядку строк файла)
_SEEDS = {
    "source": (["code"], False),
    "unit": (["code"], False),
    "region": (["kato"], False),
    "activity": (["scheme", "code"], True),
    "classifier": (["code"], False),
    "classifier_item": (["classifier_id", "code"], True),
    "indicator": (["code"], False),
}


def load_seeds(conn, folder: Path) -> None:
    """Добавляет и обновляет справочники. Псевдонимы, добавленные прямо в базе, сохраняются."""
    for table, (key, ordered) in _SEEDS.items():
        with open(Path(folder) / f"{table}.csv", newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        classifiers = dict(conn.execute("SELECT code, id FROM core.classifier").fetchall())
        parents = []
        for n, row in enumerate(rows, 1):
            if "classifier" in row:
                row["classifier_id"] = classifiers[row.pop("classifier")]
            if ordered:
                row["sort_order"] = n * 10
            if "aliases" in row:
                row["aliases"] = [a for a in row["aliases"].split("|") if a]
            parent = row.pop("parent", "")
            row.update({c: None for c, v in row.items() if v == ""})
            if parent:
                # родитель из той же схемы или классификатора
                parents.append({"parent": parent, **{f"k_{c}": row[c] for c in key}})
        cols = list(rows[0])
        merged = "ARRAY(SELECT DISTINCT a FROM unnest(t.aliases || excluded.aliases) a ORDER BY a)"
        sets = [f"{c} = {merged if c == 'aliases' else f'excluded.{c}'}" for c in cols if c not in key]
        with conn.cursor() as cur:
            cur.executemany(
                f"INSERT INTO core.{table} AS t ({', '.join(cols)}) VALUES ({', '.join(f'%({c})s' for c in cols)}) "
                f"ON CONFLICT ({', '.join(key)}) DO UPDATE SET {', '.join(sets)}", rows)
            if parents:
                group = "".join(f" AND p.{c} = c.{c}" for c in key[:-1])
                cur.executemany(
                    f"UPDATE core.{table} c SET parent_id = p.id FROM core.{table} p "
                    f"WHERE p.{key[-1]} = %(parent)s{group}"
                    + "".join(f" AND c.{c} = %(k_{c})s" for c in key), parents)
                if cur.rowcount != len(parents):
                    raise ValueError(f"{table}.csv: найдены не все родители ({cur.rowcount} из {len(parents)})")
    conn.commit()


def load_templates(conn, folder: Path) -> None:
    """Добавляет и обновляет описания листов."""
    for path in sorted(Path(folder).glob("*.json")):
        t = json.loads(path.read_text(encoding="utf-8"))
        n = conn.execute(
            """INSERT INTO core.sheet_template (code, source_id, signature, rules, priority)
               SELECT %s, id, %s, %s, %s FROM core.source WHERE code = %s
               ON CONFLICT (code) DO UPDATE SET source_id = excluded.source_id, signature = excluded.signature,
                   rules = excluded.rules, priority = excluded.priority""",
            [t["code"], Jsonb(t["signature"]), Jsonb(t["rules"]), t.get("priority", 100), t["source"]]).rowcount
        if n != 1:
            raise ValueError(f"{path.name}: неизвестный источник {t['source']}")
    conn.commit()


def load_reports(conn, folder: Path) -> None:
    """Добавляет и обновляет описания отчётов."""
    for path in sorted(Path(folder).glob("*.json")):
        r = json.loads(path.read_text(encoding="utf-8"))
        conn.execute("""INSERT INTO core.report (code, name, definition) VALUES (%s, %s, %s)
                        ON CONFLICT (code) DO UPDATE SET name = excluded.name, definition = excluded.definition""",
                     [r["code"], r["name"], Jsonb(r["definition"])])
    conn.commit()
