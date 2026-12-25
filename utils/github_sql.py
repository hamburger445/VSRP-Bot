"""In-memory SQLite database that loads from and saves to one JSON document.

The bot's queries are written for Postgres. This runs the same queries on SQLite
and converts the whole database to and from the JSON file kept on GitHub:

    {"tables": {"users": [{...}, ...]}, "seq": {"users": 12}}
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

from utils.schema import COLUMN_MIGRATIONS, SCHEMA_STATEMENTS

log = logging.getLogger("wcrp_bot.github_sql")

_NOW_DEFAULT = "(strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'))"
_CREATED = re.compile(r"CREATE TABLE IF NOT EXISTS (\w+)")


def _iso(value: datetime) -> str:
    """UTC text with fixed width, so SQLite can compare timestamps as strings."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _parse_time(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _sqlite_ddl(statement: str) -> str:
    statement = statement.replace("SERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
    statement = statement.replace("DEFAULT NOW()", f"DEFAULT {_NOW_DEFAULT}")
    return statement.replace("TIMESTAMPTZ", "TEXT")


@lru_cache(maxsize=512)
def _sqlite_query(sql: str) -> str:
    sql = re.sub(r"\$(\d+)", r"?\1", sql)
    return re.sub(r"\s+FOR\s+UPDATE\b", "", sql, flags=re.I)


def _time_columns() -> set[str]:
    names = {
        m.group(1)
        for stmt in SCHEMA_STATEMENTS
        for m in re.finditer(r"^\s*(\w+)\s+TIMESTAMPTZ", stmt, re.M)
    }
    names.update(col for _, col, kind in COLUMN_MIGRATIONS if kind.startswith("TIMESTAMPTZ"))
    return names


def _is_old_cad_table(name: str) -> bool:
    """Leftovers of the removed CAD website, dropped on load. They held login tokens.

    "SET" is a copy of a CAD user row that an old bug saved under the wrong name.
    """
    return name == "SET" or name.startswith("cad_")


class JsonDatabase:
    def __init__(self, raw: dict | None = None):
        self._time_cols = _time_columns()
        # Rows the bot has no table for. Kept as they are and written back on save.
        self._extra: dict[str, list] = {}
        self._extra_seq: dict[str, int] = {}
        self._conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.create_function("NOW", 0, lambda: _iso(datetime.now(timezone.utc)))
        for stmt in SCHEMA_STATEMENTS:
            self._conn.execute(_sqlite_ddl(stmt))
        self._tables = [m.group(1) for s in SCHEMA_STATEMENTS if (m := _CREATED.search(s))]
        for table, column, kind in COLUMN_MIGRATIONS:
            if table in self._tables and column not in self._columns(table):
                # ALTER TABLE only accepts constant defaults.
                kind = kind.replace(" DEFAULT NOW()", "").replace("TIMESTAMPTZ", "TEXT")
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        self._load(raw or {})
        self._conn.execute("PRAGMA foreign_keys = ON")

    # --- load / save ---

    def _columns(self, table: str) -> dict[str, sqlite3.Row]:
        return {r["name"]: r for r in self._conn.execute(f"PRAGMA table_info({table})")}

    def _load(self, raw: dict) -> None:
        tables = {k: v for k, v in (raw.get("tables") or {}).items() if not _is_old_cad_table(k)}
        seq = {k: int(v or 0) for k, v in (raw.get("seq") or {}).items() if not _is_old_cad_table(k)}
        for name, rows in tables.items():
            if name in self._tables:
                self._load_table(name, rows or [])
            else:
                self._extra[name] = rows or []
        for name, last in seq.items():
            if name not in self._tables:
                self._extra_seq[name] = last
            elif "id" in self._columns(name):
                self._raise_sequence(name, last)

    def _raise_sequence(self, table: str, last: int) -> None:
        """Never hand out an ID that was used before, even if that row was deleted."""
        row = self._conn.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
        if row is None:
            self._conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, last))
        elif row["seq"] < last:
            self._conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (last, table))

    def _load_table(self, table: str, rows: list[dict]) -> None:
        columns = self._columns(table)
        rejected = []
        for row in rows:
            item = {}
            for key, value in row.items():
                if key not in columns:
                    if key == "id":  # older saves put an unused id on every table
                        continue
                    self._conn.execute(f'ALTER TABLE {table} ADD COLUMN "{key}"')
                    columns = self._columns(table)
                if value is None and columns[key]["notnull"]:
                    continue
                item[key] = json.dumps(value) if isinstance(value, (dict, list)) else value
            # Older saves had no defaults. Don't invent a creation date for those rows.
            if "created_at" in columns:
                item.setdefault("created_at", None)
            names = ", ".join(f'"{k}"' for k in item)
            marks = ", ".join("?" * len(item))
            try:
                self._conn.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(item.values()))
            except sqlite3.Error as exc:
                log.warning("Kept a %s row aside, it does not fit the table: %s", table, exc)
                rejected.append(row)
        if rejected:
            self._extra[f"{table}__rejected"] = self._extra.get(f"{table}__rejected", []) + rejected

    def dump(self) -> dict[str, Any]:
        tables = {name: list(rows) for name, rows in self._extra.items()}
        for name in self._tables:
            tables[name] = [dict(r) for r in self._conn.execute(f"SELECT * FROM {name}")]
        seq = dict(self._extra_seq)
        seq.update({r["name"]: r["seq"] for r in self._conn.execute("SELECT name, seq FROM sqlite_sequence")})
        return {"tables": tables, "seq": seq}

    # --- queries ---

    @property
    def changes(self) -> int:
        """Rows changed since start. A write that changed nothing leaves it alone."""
        return self._conn.total_changes

    def _row(self, row: sqlite3.Row) -> dict[str, Any]:
        return {k: _parse_time(row[k]) if k in self._time_cols else row[k] for k in row.keys()}

    def run(self, sql: str, args: tuple = (), mode: str = "fetch") -> Any:
        params = tuple(_iso(a) if isinstance(a, datetime) else a for a in args)
        cursor = self._conn.execute(_sqlite_query(sql), params)
        if mode == "execute":
            verb = sql.split(None, 1)[0].upper()
            return f"{verb} {max(cursor.rowcount, 0)}"
        rows = [self._row(r) for r in cursor.fetchall()]
        if mode == "fetch":
            return rows
        if not rows:
            return None
        return rows[0] if mode == "fetchrow" else next(iter(rows[0].values()))

    @contextmanager
    def transaction(self):
        self._conn.execute("BEGIN")
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")
