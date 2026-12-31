"""Who may see whose cards: `$MTGC_HOME/sharing.sqlite`.

Invite links, requests and permissions, keyed by account database_id, and nothing
else. The file is deliberately not backed up and `deploy/restore.sh` deletes it,
so a restore never gives back access that was taken away. It is outside
`tenants/`, which is replicated whole.

`permission` is one row a direction: `viewer` may see `owner`'s cards while
`allowed` is 1. A row switched off stays, so that the two stay friends and the
switch can be turned on again. `request` is one row a direction too: `asked_at`
is set while a request stands, and `ignored_at` and `ignores` are kept after it,
which is what stops a second Ignore being asked around.

These are the rows only; the rules are `services/friends.py`.
"""

from __future__ import annotations

import contextlib
import secrets
import sqlite3

from mtg_collector.tenancy import paths
from mtg_collector.utils import now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS invite (
    token       TEXT PRIMARY KEY,
    owner       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    replaced_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS invite_current ON invite(owner) WHERE replaced_at IS NULL;

CREATE TABLE IF NOT EXISTS permission (
    owner      TEXT NOT NULL,
    viewer     TEXT NOT NULL,
    allowed    INTEGER NOT NULL CHECK (allowed IN (0, 1)),
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner, viewer),
    CHECK (owner != viewer)
);

CREATE TABLE IF NOT EXISTS request (
    asker      TEXT NOT NULL,
    owner      TEXT NOT NULL,
    email      TEXT NOT NULL,
    asked_at   TEXT,
    ignored_at TEXT,
    ignores    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (asker, owner),
    CHECK (asker != owner)
);

-- The accounts whose cards the materializer copies (db/friends_copy.py).
CREATE TABLE IF NOT EXISTS copied (database_id TEXT PRIMARY KEY);
"""


def open_sharing() -> sqlite3.Connection:
    path = paths.sharing_file()
    paths.ensure_private_dir(path.parent)
    conn = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    return conn


@contextlib.contextmanager
def writing(conn):
    """One write transaction, so that what was read in it still holds when written."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


# -- invites ------------------------------------------------------------------

def invite(conn, token: str):
    return conn.execute("SELECT * FROM invite WHERE token = ?", (token,)).fetchone()


def current_token(conn, owner: str) -> str:
    """`owner`'s working link, made if there is none."""
    with writing(conn):
        row = conn.execute(
            "SELECT token FROM invite WHERE owner = ? AND replaced_at IS NULL", (owner,)).fetchone()
        if row:
            return row["token"]
        return _new_token(conn, owner)


def replace_token(conn, owner: str) -> str:
    with writing(conn):
        conn.execute(
            "UPDATE invite SET replaced_at = ? WHERE owner = ? AND replaced_at IS NULL",
            (now_iso(), owner))
        return _new_token(conn, owner)


def _new_token(conn, owner: str) -> str:
    token = secrets.token_urlsafe(16)
    conn.execute(
        "INSERT INTO invite (token, owner, created_at) VALUES (?, ?, ?)",
        (token, owner, now_iso()))
    return token


# -- permissions and requests -------------------------------------------------

def permission(conn, owner: str, viewer: str):
    return conn.execute(
        "SELECT * FROM permission WHERE owner = ? AND viewer = ?", (owner, viewer)).fetchone()


def set_permission(conn, owner: str, viewer: str, allowed: bool) -> None:
    conn.execute(
        "INSERT INTO permission (owner, viewer, allowed, created_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(owner, viewer) DO UPDATE SET allowed = excluded.allowed",
        (owner, viewer, int(allowed), now_iso()))


def request(conn, asker: str, owner: str):
    return conn.execute(
        "SELECT * FROM request WHERE asker = ? AND owner = ?", (asker, owner)).fetchone()


def put_request(conn, asker: str, owner: str, email: str, asked_at: str) -> None:
    conn.execute(
        "INSERT INTO request (asker, owner, email, asked_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(asker, owner) DO UPDATE SET email = excluded.email, "
        "asked_at = excluded.asked_at",
        (asker, owner, email, asked_at))


def answer_request(conn, asker: str, owner: str) -> None:
    conn.execute(
        "UPDATE request SET asked_at = NULL WHERE asker = ? AND owner = ?", (asker, owner))


def ignore_request(conn, asker: str, owner: str, when: str) -> None:
    conn.execute(
        "UPDATE request SET asked_at = NULL, ignored_at = ?, ignores = ignores + 1 "
        "WHERE asker = ? AND owner = ?", (when, asker, owner))


def requests_to(conn, owner: str):
    return conn.execute(
        "SELECT * FROM request WHERE owner = ? AND asked_at IS NOT NULL ORDER BY asked_at, asker",
        (owner,)).fetchall()


def linked(conn, database_id: str) -> set[str]:
    """Everyone with a permission row with `database_id`, in either direction."""
    rows = conn.execute(
        "SELECT viewer AS other FROM permission WHERE owner = ?1 "
        "UNION SELECT owner FROM permission WHERE viewer = ?1", (database_id,))
    return {r["other"] for r in rows}


def unlink(conn, one: str, other: str) -> None:
    """End both permissions and any open request between two accounts."""
    for a, b in ((one, other), (other, one)):
        conn.execute("DELETE FROM permission WHERE owner = ? AND viewer = ?", (a, b))
        answer_request(conn, a, b)
        conn.execute("DELETE FROM request WHERE asker = ? AND owner = ? AND ignores = 0", (a, b))


# -- copies -------------------------------------------------------------------

def allowed(conn) -> list[tuple[str, str]]:
    """(viewer, owner) for every permission that is switched on."""
    return [tuple(r) for r in conn.execute(
        "SELECT viewer, owner FROM permission WHERE allowed = 1")]


def copied(conn) -> set[str]:
    """The accounts whose cards the materializer copies."""
    return {r[0] for r in conn.execute("SELECT database_id FROM copied")}


def set_copied(conn, database_ids: set[str]) -> None:
    """Writes only what changes: the materializer wakes on every write."""
    have = copied(conn)
    if have == database_ids:
        return
    with writing(conn):
        conn.execute("DELETE FROM copied")
        conn.executemany("INSERT INTO copied VALUES (?)", [(i,) for i in sorted(database_ids)])


# -- an account that closes ---------------------------------------------------

_NAMING = {"invite": "owner = ?1", "permission": "owner = ?1 OR viewer = ?1",
           "request": "asker = ?1 OR owner = ?1", "copied": "database_id = ?1"}


def forget(database_id: str) -> None:
    """Delete every link, permission and request that names the account, and check it."""
    if not paths.sharing_file().exists():
        return
    with contextlib.closing(open_sharing()) as conn:
        with writing(conn):
            for table, where in _NAMING.items():
                conn.execute(f"DELETE FROM {table} WHERE {where}", (database_id,))
        left = [table for table, where in _NAMING.items()
                if conn.execute(f"SELECT 1 FROM {table} WHERE {where}", (database_id,)).fetchone()]
    if left:
        raise RuntimeError(f"{database_id} is still named in sharing.sqlite: {', '.join(left)}")
