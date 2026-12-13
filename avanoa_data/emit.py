"""Write a Dataset as SQL (SQLite and PostgreSQL dialects) and build a SQLite file from that SQL.

The INSERT statements are the same for both dialects: standard-quoted strings, TRUE/FALSE,
and JSON as string literals (PostgreSQL casts them to JSONB on insert). Only the schema's JSON
type and the file header differ.
"""

import json
import math
import os
import sqlite3
from importlib import resources
from pathlib import Path

from .model import COLUMNS, Json

DIALECTS = ("sqlite", "postgres")
BATCH_ROWS = 250

HEADERS = {
    "sqlite": "PRAGMA foreign_keys = ON;\n",
    "postgres": "SET client_encoding = 'UTF8';\nSET standard_conforming_strings = on;\n",
}


def schema_sql(dialect):
    template = resources.files(__package__).joinpath("schema.sql").read_text(encoding="utf-8")
    return template.replace("{{JSON}}", {"sqlite": "JSON", "postgres": "JSONB"}[dialect])


def literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"cannot store {value!r} portably")
        return repr(value)
    if isinstance(value, Json):
        value = json.dumps(value.value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("NUL characters cannot be stored in PostgreSQL text")
        return "'" + value.replace("'", "''") + "'"
    raise TypeError(f"no SQL literal for {type(value).__name__}")


def data_statements(dataset):
    """Yield the INSERT statements for every table, in foreign-key order."""
    for table, columns in COLUMNS.items():
        rows = dataset.tables[table]
        head = f"INSERT INTO {table} ({', '.join(columns)}) VALUES\n"
        for start in range(0, len(rows), BATCH_ROWS):
            batch = rows[start:start + BATCH_ROWS]
            values = ",\n".join("(" + ", ".join(literal(row[c]) for c in columns) + ")" for row in batch)
            yield head + values + ";\n"


def write_sql(dataset, out_dir):
    """Write schema.<dialect>.sql and data.<dialect>.sql; return the paths written."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for dialect in DIALECTS:
        schema_path = out_dir / f"schema.{dialect}.sql"
        schema_path.write_text(schema_sql(dialect), encoding="utf-8")
        data_path = out_dir / f"data.{dialect}.sql"
        with open(data_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(HEADERS[dialect])
            fh.write("BEGIN;\n")
            for statement in data_statements(dataset):
                fh.write(statement)
            fh.write("COMMIT;\n")
        written += [schema_path, data_path]
    return written


def build_sqlite(sql_dir, output):
    """Build a SQLite database by running the generated SQLite SQL files (so they get tested)."""
    sql_dir, output = Path(sql_dir), Path(output)
    temp = output.with_name(output.name + ".tmp")
    temp.unlink(missing_ok=True)
    db = sqlite3.connect(temp)
    try:
        db.executescript((sql_dir / "schema.sqlite.sql").read_text(encoding="utf-8"))
        db.executescript((sql_dir / "data.sqlite.sql").read_text(encoding="utf-8"))
        problems = db.execute("PRAGMA foreign_key_check").fetchall()
        if problems:
            raise RuntimeError(f"foreign key problems in the SQLite build: {problems[:5]}")
        db.execute("ANALYZE")
        db.commit()
        db.execute("VACUUM")
    finally:
        db.close()
    os.replace(temp, output)
    return output


def counts_sql():
    """One query that lists 'table|rows' for every table, for comparing SQLite and PostgreSQL."""
    parts = [f"SELECT '{table}' AS t, COUNT(*) AS n FROM {table}" for table in COLUMNS]
    return "\nUNION ALL ".join(parts) + "\nORDER BY t;\n"


def sqlite_counts(path):
    db = sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True)
    try:
        return db.execute(counts_sql()).fetchall()
    finally:
        db.close()
