"""Reading and re-driving the holdings outbox (lakehouse K4).

The triggers in `db/schema.py` (HOLDINGS_OUTBOX_SQL) append to `holdings_outbox`
in the mutation's own transaction.  This module is the other half: `emit`
re-appends every current row (backfill for rows that predate the triggers,
redrive after a lost shipment, DR after a restore) and `fold` reduces the log
to the holdings it describes.  Both are idempotent in effect, because a reader
keeps the highest `seq` per (source, row_id): emitting twice changes the log,
never the folded result.
"""

import json
import re
import sqlite3

from mtg_collector.lake.resolve import resolve

SOURCES = ("collection", "sealed_collection")


def _columns(conn: sqlite3.Connection, source: str) -> list[str]:
    """The columns the insert trigger ships, read from it so there is one list."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = ?",
        (f"holdings_outbox_{source}_insert",),
    ).fetchone()
    if row is None:
        raise RuntimeError(f"holdings_outbox_{source}_insert trigger is missing")
    return re.findall(r"'(\w+)', NEW\.\w+", row[0].split("json_object(", 1)[1])


def _payload_sql(conn: sqlite3.Connection, source: str) -> str:
    """A row of `source` as the JSON object the triggers ship."""
    obj = ", ".join(f"'{c}', {c}" for c in _columns(conn, source))
    return f"json_object({obj})"


def shipped_columns(conn: sqlite3.Connection, source: str) -> list[str]:
    return _columns(conn, source)


def emit(conn: sqlite3.Connection, source: str | None = None,
         row_ids: list[int] | None = None) -> int:
    """Append an upsert for every current row of `source` (default: both), or,
    given `row_ids` (which needs a `source`), for those of its rows that still exist.

    Returns the number of outbox rows written.  Runs in one transaction.
    """
    if row_ids is not None and source is None:
        raise ValueError("row_ids names rows of one source")
    written = 0
    for src in [source] if source else SOURCES:
        if src not in SOURCES:
            raise ValueError(f"unknown holdings source {src!r}")
        only = ""
        if row_ids is not None:
            conn.execute("CREATE TEMP TABLE IF NOT EXISTS emit_ids (id INTEGER PRIMARY KEY)")
            conn.execute("DELETE FROM emit_ids")
            conn.executemany("INSERT OR IGNORE INTO emit_ids VALUES (?)", [(i,) for i in row_ids])
            only = " WHERE id IN (SELECT id FROM emit_ids)"
        cur = conn.execute(
            f"INSERT INTO holdings_outbox (source, row_id, op, payload) "
            f"SELECT '{src}', id, 'upsert', {_payload_sql(conn, src)} FROM {src}{only} ORDER BY id"
        )
        written += cur.rowcount
    conn.commit()
    return written


def fold(conn: sqlite3.Connection) -> dict[str, dict[int, dict]]:
    """Reduce the log: per source, row_id -> payload of the latest op, deletes dropped."""
    rows = conn.execute("SELECT seq, source, row_id, op, payload FROM holdings_outbox")
    resolved = resolve(rows)
    return {s: resolved.get(s, {}) for s in SOURCES}


def current(conn: sqlite3.Connection) -> dict[str, dict[int, dict]]:
    """The holdings as the tables hold them now, in the shipped shape."""
    out: dict[str, dict[int, dict]] = {}
    for src in SOURCES:
        # Through json_object, as the triggers do, so a value compares equal to its shipped form.
        out[src] = {
            r[0]: json.loads(r[1])
            for r in conn.execute(f"SELECT id, {_payload_sql(conn, src)} FROM {src}")
        }
    return out
