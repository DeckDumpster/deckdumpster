"""The control plane: which tenants exist, who may reach them, and their secrets.

`registry.sqlite` holds seven tables and no tenant data. `user` lists accounts by an
opaque `database_id`, the only thing any path is ever built from (see
`mtg_collector.tenancy.paths`). A person names an account by that id or by an
invited email (`accounts_named`). `user_identity` invites a verified email to one
database_id; the first OIDC account to sign in with it claims it, and from then on
that account's `(issuer, sub)` decides, whatever its email becomes. `tenant_key` holds a tenant's encrypted secret. `lake_tenant_key`
holds whether that tenant's lake key may still be derived. `subject_binding`
remembers which email an OIDC `(issuer, sub)` signed in as, for access tokens
that carry no email; it names no tenant, `user_identity` decides that. `machine_binding`
binds a client_credentials client id to one database_id, for reads only. `account_name`
holds the name a person chose for friends to see, unique ignoring capitals.

Rules live in the schema as CHECKs and partial unique indexes, not only in the
functions below, so a hand-written INSERT cannot break them.

Closing (detach) and deleting (purge) an account also end everything it shares
(`db/sharing.py`), and a reattached one starts with none. Neither is done until
its cards are confirmed gone from friends' files (`db/friends_copy.py`).

Lifecycle: create -> active; detach -> retired (files stay, nobody can reach
them); reattach -> active again; purge -> files and key gone, row kept. A purged
row is never deleted: its database_id stays spent, and its email may be invited
to a new account with a new database_id and so a new set of files.
"""

import os
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Optional

from mtg_collector.db import friends_copy, sharing
from mtg_collector.lake import keys as lake_keys
from mtg_collector.tenancy import keycrypt, paths
from mtg_collector.utils import now_iso

REGISTRY_VERSION = 6

REGISTRY_SQL = """
CREATE TABLE IF NOT EXISTS user (
    database_id TEXT PRIMARY KEY
        CHECK (length(database_id) = 26
               AND database_id NOT GLOB '*[^0-9A-HJKMNP-TV-Z]*'
               AND substr(database_id, 1, 1) <= '7'),
    created_at  TEXT NOT NULL,
    retired_at  TEXT,
    purged_at   TEXT,
    CHECK (purged_at IS NULL OR retired_at IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS user_identity (
    email       TEXT NOT NULL
        CHECK (email = lower(email) AND email = trim(email)
               AND email LIKE '_%@_%.%' AND email NOT LIKE '% %'),
    database_id TEXT NOT NULL REFERENCES user(database_id),
    created_at  TEXT NOT NULL,
    retired_at  TEXT,
    -- The OIDC account that claimed the invitation; both NULL until one has.
    account_issuer TEXT,
    account_sub    TEXT CHECK ((account_issuer IS NULL) = (account_sub IS NULL))
);

-- One active tenant per email.
CREATE UNIQUE INDEX IF NOT EXISTS user_identity_active_email
    ON user_identity(email) WHERE retired_at IS NULL;
CREATE INDEX IF NOT EXISTS user_identity_database_id ON user_identity(database_id);

-- Learned at website sign-in (oidc.Oidc.callback): the email an account last
-- signed in with.  It opens nothing by itself; resolve_account decides.
CREATE TABLE IF NOT EXISTS subject_binding (
    issuer     TEXT NOT NULL,
    sub        TEXT NOT NULL CHECK (length(sub) > 0),
    email      TEXT NOT NULL
        CHECK (email = lower(email) AND email = trim(email)
               AND email LIKE '_%@_%.%' AND email NOT LIKE '% %'),
    learned_at TEXT NOT NULL,
    PRIMARY KEY (issuer, sub)
);

-- A machine client (MTGC_MACHINE_CLIENTS) bound to a tenant.  Reads only: the
-- app refuses every method but GET for it (oidc.OidcMiddleware).
CREATE TABLE IF NOT EXISTS machine_binding (
    client_id   TEXT NOT NULL CHECK (length(client_id) > 0 AND client_id = trim(client_id)),
    database_id TEXT NOT NULL REFERENCES user(database_id),
    created_at  TEXT NOT NULL,
    retired_at  TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS machine_binding_active_client
    ON machine_binding(client_id) WHERE retired_at IS NULL;

CREATE TABLE IF NOT EXISTS tenant_key (
    database_id TEXT PRIMARY KEY REFERENCES user(database_id),
    ciphertext  BLOB NOT NULL,
    updated_at  TEXT NOT NULL
);

-- Lake key state (lakehouse K7, mtg_collector/lake/keys.py).  Nothing secret:
-- the key itself is HKDF(master, database_id) and is never stored.  No foreign
-- key to user, deliberately: a tombstone must outlive anything that happens to
-- the user row.  A tombstone is terminal, in the schema and not only the code.
CREATE TABLE IF NOT EXISTS lake_tenant_key (
    database_id   TEXT PRIMARY KEY
        CHECK (length(database_id) = 26
               AND database_id NOT GLOB '*[^0-9A-HJKMNP-TV-Z]*'),
    state         TEXT NOT NULL CHECK (state IN ('active', 'tombstoned')),
    registered_at TEXT NOT NULL,
    tombstoned_at TEXT,
    reason        TEXT,
    CHECK ((state = 'tombstoned') = (tombstoned_at IS NOT NULL))
);
CREATE TRIGGER IF NOT EXISTS lake_tenant_key_terminal
    BEFORE UPDATE ON lake_tenant_key
    WHEN OLD.state = 'tombstoned'
    BEGIN SELECT RAISE(ABORT, 'a lake key tombstone is terminal'); END;
CREATE TRIGGER IF NOT EXISTS lake_tenant_key_no_delete
    BEFORE DELETE ON lake_tenant_key
    BEGIN SELECT RAISE(ABORT, 'lake key state is never deleted'); END;
"""


# Version 5. Apart from REGISTRY_SQL because an older user_identity has no such columns yet.
ACCOUNT_COLUMNS_SQL = (
    "ALTER TABLE user_identity ADD COLUMN account_issuer TEXT",
    "ALTER TABLE user_identity ADD COLUMN account_sub TEXT "
    "CHECK ((account_issuer IS NULL) = (account_sub IS NULL))",
    # Whoever already signed in keeps their tenant even if their email changes before
    # their next visit. An email two accounts used is left for the next one to claim.
    "UPDATE user_identity SET (account_issuer, account_sub) = "
    "(SELECT s.issuer, s.sub FROM subject_binding s WHERE s.email = user_identity.email) "
    "WHERE retired_at IS NULL AND "
    "(SELECT count(*) FROM subject_binding s WHERE s.email = user_identity.email) = 1",
)
ACCOUNT_INDEX_SQL = (
    "CREATE UNIQUE INDEX IF NOT EXISTS user_identity_active_account "
    "ON user_identity(account_issuer, account_sub) "
    "WHERE retired_at IS NULL AND account_sub IS NOT NULL"
)

# Apart from REGISTRY_SQL, which only a registry older than REGISTRY_VERSION runs: this table
# arrived without a new version, so that the build before it still opens the registry.
NAME_SQL = """
CREATE TABLE IF NOT EXISTS account_name (
    database_id TEXT PRIMARY KEY REFERENCES user(database_id),
    name        TEXT NOT NULL UNIQUE COLLATE NOCASE
        CHECK (length(name) BETWEEN 2 AND 20 AND name NOT GLOB '*[^A-Za-z0-9_-]*')
)
"""
NAME_RULE = "2 to 20 letters, numbers, - or _"
_NAME = re.compile(r"[A-Za-z0-9_-]{2,20}")


class RegistryError(Exception):
    """A registry rule refused the operation."""


class NameNotAllowed(RegistryError):
    """A name that breaks NAME_RULE."""


class NameTaken(RegistryError):
    """A name another account has, in any capitals."""


class RegistryTooNewError(RegistryError):
    """registry.sqlite was written by newer code than this process runs."""


def open_registry(path=None, *, create: bool = True) -> sqlite3.Connection:
    path = str(path or paths.registry_file())
    if not create and not os.path.exists(path):
        raise RegistryError(f"no registry at {path}")
    paths.ensure_private_dir(Path(path).parent)
    conn = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    found = conn.execute("PRAGMA user_version").fetchone()[0]
    if found > REGISTRY_VERSION:
        conn.close()
        raise RegistryTooNewError(
            f"registry records version {found}, this code understands up to "
            f"{REGISTRY_VERSION}; refusing to open it"
        )
    if found < REGISTRY_VERSION:
        conn.executescript(REGISTRY_SQL)
        _add_account_columns(conn)
        _drop_handle_column(conn)
        conn.execute(f"PRAGMA user_version = {REGISTRY_VERSION}")
    conn.execute(NAME_SQL)
    return conn


def _add_account_columns(conn) -> None:
    with _tx(conn):
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(user_identity)")}
        if "account_sub" not in columns:
            for statement in ACCOUNT_COLUMNS_SQL:
                conn.execute(statement)
        conn.execute(ACCOUNT_INDEX_SQL)


def _drop_handle_column(conn) -> None:
    """Version 6. The index goes first: SQLite keeps a column an index names."""
    with _tx(conn):
        if "handle" in {r["name"] for r in conn.execute("PRAGMA table_info(user)")}:
            conn.execute("DROP INDEX IF EXISTS user_active_handle")
            conn.execute("ALTER TABLE user DROP COLUMN handle")


class _tx:
    """BEGIN IMMEDIATE ... COMMIT, turning constraint failures into RegistryError."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.conn.execute("COMMIT")
            return False
        self.conn.execute("ROLLBACK")
        if issubclass(exc_type, sqlite3.IntegrityError):
            raise RegistryError(f"registry rule refused it: {exc}") from exc
        return False


def accounts_named(conn, name: str):
    """Every account `name` fits, in any state, the most recently detached first.

    `name` is a database_id, or an email invited to the account: for a detached or
    purged account, one that was still invited when it was detached.
    """
    return conn.execute(
        "SELECT * FROM user u WHERE u.database_id = ? OR EXISTS ("
        "  SELECT 1 FROM user_identity i WHERE i.database_id = u.database_id "
        "  AND i.email = ? AND i.retired_at IS u.retired_at) "
        "ORDER BY u.retired_at DESC, u.database_id DESC",
        (name, _normalise_email(name)),
    ).fetchall()


def find_tenant(conn, name: str):
    """The active account a database_id or email names."""
    for row in accounts_named(conn, name):
        if state(row) == "active":
            return row
    raise RegistryError(f"no active account {name!r}")


def find_detached(conn, name: str):
    """The most recently detached, unpurged account `name` fits."""
    for row in accounts_named(conn, name):
        if state(row) == "detached":
            return row
    raise RegistryError(f"no detached account {name!r}")


def find_unpurged(conn, name: str):
    """The one unpurged account `name` fits, or None. Deletion never chooses between two."""
    rows = [r for r in accounts_named(conn, name) if state(r) != "purged"]
    if len(rows) > 1:
        ids = ", ".join(f"{r['database_id']} ({state(r)})" for r in rows)
        raise RegistryError(
            f"{name} fits more than one account: {ids}; nothing was deleted, name one by its id")
    return rows[0] if rows else None


def _normalise_email(email: str) -> str:
    return email.strip().lower()


def invitable(conn, email: str) -> str:
    """`email` normalised, or refused: not an address, or an active account's already."""
    email = _normalise_email(email)
    if not conn.execute("SELECT ?1 LIKE '_%@_%.%' AND ?1 NOT LIKE '% %'", (email,)).fetchone()[0]:
        raise RegistryError(f"{email!r} is not an email address")
    database_id = resolve_identity(conn, email)
    if database_id is not None:
        raise RegistryError(f"{email} is already invited to an active account ({database_id})")
    return email


def _insert_user(conn, database_id: str) -> None:
    conn.execute(
        "INSERT INTO user (database_id, created_at) VALUES (?, ?)", (database_id, now_iso()),
    )


def _invite(conn, database_id: str, email: str) -> None:
    conn.execute(
        "INSERT INTO user_identity (email, database_id, created_at) VALUES (?, ?, ?)",
        (email, database_id, now_iso()),
    )


def state(row) -> str:
    if row["purged_at"]:
        return "purged"
    return "detached" if row["retired_at"] else "active"


def list_tenants(conn):
    """Every account, with the emails that name it (None when it has none)."""
    return conn.execute(
        "SELECT u.*, (SELECT group_concat(i.email, ', ') FROM user_identity i "
        "             WHERE i.database_id = u.database_id AND i.retired_at IS u.retired_at) AS emails, "
        "       EXISTS (SELECT 1 FROM tenant_key k WHERE k.database_id = u.database_id) AS has_key "
        "FROM user u ORDER BY u.created_at, u.database_id"
    ).fetchall()


def create_tenant(conn, email: str, *, init_files: bool = True) -> str:
    """Register a new account, invite `email` to it and create its empty database.
    Returns its database_id."""
    email = invitable(conn, email)
    database_id = paths.new_database_id()
    db_file = paths.tenant_db_file(database_id)
    paths.ensure_private_dir(db_file.parent)
    with _tx(conn):
        _insert_user(conn, database_id)
        _invite(conn, database_id, email)
        lake_keys.register(conn, database_id)
        if init_files:
            try:
                _init_tenant_file(database_id)
            except BaseException:
                for f in paths.tenant_sqlite_siblings(database_id):
                    f.unlink(missing_ok=True)
                raise
    return database_id


def _init_tenant_file(database_id: str) -> None:
    from mtg_collector.db.connection import open_connection
    from mtg_collector.db.schema import init_db

    shared = paths.shared_file()
    conn = open_connection(str(paths.tenant_db_file(database_id)), str(shared))
    with closing(conn):
        init_db(conn)
        conn.commit()


def detach_tenant(conn, name: str) -> str:
    """Make the tenant unreachable. Files stay; identities are retired with it.
    Raises, with the tenant closed, while friends' files still hold its cards;
    on a detached tenant it checks that again."""
    try:
        row = find_tenant(conn, name)
    except RegistryError:
        row = find_unpurged(conn, name)
        if row is None:
            raise
    ts = now_iso()
    sharing.forget(row["database_id"])
    if state(row) == "active":
        with _tx(conn):
            conn.execute(
                "UPDATE user SET retired_at = ? WHERE database_id = ?", (ts, row["database_id"]))
            conn.execute(
                "UPDATE user_identity SET retired_at = ? "
                "WHERE database_id = ? AND retired_at IS NULL",
                (ts, row["database_id"]),
            )
    _close_copies(row["database_id"])
    return row["database_id"]


def _close_copies(database_id: str) -> None:
    try:
        friends_copy.close_account(database_id)
    except friends_copy.FriendsCopyError as exc:
        raise RegistryError(str(exc)) from exc


def reattach_tenant(conn, name: str) -> str:
    """Bring a detached tenant back, with the identities that went with it."""
    row = find_detached(conn, name)
    if not paths.tenant_db_file(row["database_id"]).exists():
        raise RegistryError(f"tenant {row['database_id']} has no database file to reattach")
    # A release before sharing could have detached it and left its rows behind.
    sharing.forget(row["database_id"])
    with _tx(conn):
        conn.execute(
            "UPDATE user SET retired_at = NULL WHERE database_id = ?", (row["database_id"],),
        )
        conn.execute(
            "UPDATE user_identity SET retired_at = NULL "
            "WHERE database_id = ? AND retired_at = ?",
            (row["database_id"], row["retired_at"]),
        )
    return row["database_id"]


def purge_tenant(conn, name: str) -> str:
    """Delete a detached tenant's files and key. The registry row stays, spent."""
    row = find_unpurged(conn, name)
    if row is None:
        raise RegistryError(f"no detached account {name!r}")
    if state(row) == "active":
        raise RegistryError(f"account {name!r} is active; detach it before purging")
    database_id = row["database_id"]
    # Raises while anything shared still names it, so the purge is not reported done.
    sharing.forget(database_id)
    _close_copies(database_id)
    with _tx(conn):
        conn.execute("UPDATE user SET purged_at = ? WHERE database_id = ?", (now_iso(), database_id))
        conn.execute("DELETE FROM tenant_key WHERE database_id = ?", (database_id,))
        conn.execute("DELETE FROM account_name WHERE database_id = ?", (database_id,))
        lake_keys.tombstone_in_tx(conn, database_id, "tenant purged")
        for f in paths.tenant_sqlite_siblings(database_id):
            f.unlink(missing_ok=True)
        from mtg_collector.tenancy import images as image_store

        for kind in image_store.KINDS:
            for name in image_store.names(database_id, kind):
                image_store.delete(database_id, kind, name)
        files = paths.tenant_files_dir(database_id)
        if files.exists():
            shutil.rmtree(files)
    return database_id


def adopt_database(conn, source: str, *, email: Optional[str] = None) -> str:
    """Register an existing database file as a new tenant, inviting `email` if one is
    given. The source is copied, not moved."""
    from mtg_collector.db.connection import file_schema_version, refuse_if_newer

    if email is not None:
        email = invitable(conn, email)
    if not os.path.isfile(source):
        raise RegistryError(f"no such database: {source}")
    database_id = paths.new_database_id()
    dest = paths.tenant_db_file(database_id)
    paths.ensure_private_dir(dest.parent)
    with _tx(conn):
        _insert_user(conn, database_id)
        if email is not None:
            _invite(conn, database_id, email)
        lake_keys.register(conn, database_id)
        try:
            src = sqlite3.connect("file:" + os.path.abspath(source) + "?mode=ro", uri=True)
            with closing(src):
                if src.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RegistryError(f"{source} fails PRAGMA quick_check")
                if file_schema_version(src) == 0:
                    raise RegistryError(f"{source} has no schema_version; not an mtgc database")
                refuse_if_newer(src)
                out = sqlite3.connect(str(dest))
                with closing(out):
                    src.backup(out)
        except BaseException:
            for f in paths.tenant_sqlite_siblings(database_id):
                f.unlink(missing_ok=True)
            raise
    return database_id


def migrate_tenant(database_id: str) -> tuple[int, int]:
    """Bring one tenant file to the current schema. Returns (before, after)."""
    from mtg_collector.db.connection import file_schema_version, open_connection
    from mtg_collector.db.schema import init_db

    conn = open_connection(str(paths.tenant_db_file(database_id)), str(paths.shared_file()))
    with closing(conn):
        before = file_schema_version(conn)
        init_db(conn)
        conn.commit()
        return before, file_schema_version(conn)


def add_identity(conn, name: str, email: str) -> None:
    row = find_tenant(conn, name)
    email = invitable(conn, email)
    with _tx(conn):
        _invite(conn, row["database_id"], email)


def remove_identity(conn, email: str) -> None:
    email = _normalise_email(email)
    with _tx(conn):
        n = conn.execute(
            "UPDATE user_identity SET retired_at = ? WHERE email = ? AND retired_at IS NULL",
            (now_iso(), email),
        ).rowcount
        if n == 0:
            raise RegistryError(f"no active identity {email!r}")


def list_identities(conn, name: Optional[str] = None):
    sql = (
        "SELECT i.email, i.database_id, i.created_at, "
        "       i.account_sub IS NOT NULL AS claimed, s.email AS account_email "
        "FROM user_identity i JOIN user u USING (database_id) "
        "LEFT JOIN subject_binding s ON s.issuer = i.account_issuer AND s.sub = i.account_sub "
        "WHERE i.retired_at IS NULL AND u.retired_at IS NULL"
    )
    args: tuple = ()
    if name:
        sql += " AND u.database_id = ?"
        args = (find_tenant(conn, name)["database_id"],)
    return conn.execute(sql + " ORDER BY i.email", args).fetchall()


def resolve_identity(conn, email: str) -> Optional[str]:
    """The database_id an email was invited to, claimed or not, or None."""
    row = conn.execute(
        "SELECT i.database_id FROM user_identity i JOIN user u USING (database_id) "
        "WHERE i.email = ? AND i.retired_at IS NULL AND u.retired_at IS NULL",
        (_normalise_email(email),),
    ).fetchone()
    return row[0] if row else None


def resolve_invitation(conn, email: str) -> Optional[str]:
    """The database_id of an invitation no account has claimed, or None."""
    row = conn.execute(
        "SELECT i.database_id FROM user_identity i JOIN user u USING (database_id) "
        "WHERE i.email = ? AND i.account_sub IS NULL "
        "AND i.retired_at IS NULL AND u.retired_at IS NULL",
        (_normalise_email(email),),
    ).fetchone()
    return row[0] if row else None


def _account_database_id(conn, issuer: str, sub: str) -> Optional[str]:
    row = conn.execute(
        "SELECT i.database_id FROM user_identity i JOIN user u USING (database_id) "
        "WHERE i.account_issuer = ? AND i.account_sub = ? "
        "AND i.retired_at IS NULL AND u.retired_at IS NULL",
        (issuer, sub),
    ).fetchone()
    return row[0] if row else None


def resolve_account(conn, issuer: str, sub: str, email: str) -> Optional[str]:
    """The database_id an OIDC account opens, or None.

    `email` counts only for an account that has no tenant: it claims the invitation
    sent to that address, if no other account has.
    """
    database_id = _account_database_id(conn, issuer, sub)
    if database_id is not None or resolve_invitation(conn, email) is None:
        return database_id
    with _tx(conn):
        # Read again under the write lock: a page's requests arrive together.
        if _account_database_id(conn, issuer, sub) is None:
            conn.execute(
                "UPDATE user_identity SET account_issuer = ?, account_sub = ? "
                "WHERE email = ? AND retired_at IS NULL AND account_sub IS NULL",
                (issuer, sub, _normalise_email(email)),
            )
    return _account_database_id(conn, issuer, sub)


def add_machine_binding(conn, name: str, client_id: str) -> None:
    row = find_tenant(conn, name)
    with _tx(conn):
        conn.execute(
            "INSERT INTO machine_binding (client_id, database_id, created_at) VALUES (?, ?, ?)",
            (client_id.strip(), row["database_id"], now_iso()),
        )


def remove_machine_binding(conn, client_id: str) -> None:
    with _tx(conn):
        n = conn.execute(
            "UPDATE machine_binding SET retired_at = ? WHERE client_id = ? AND retired_at IS NULL",
            (now_iso(), client_id.strip()),
        ).rowcount
        if n == 0:
            raise RegistryError(f"no active machine binding {client_id!r}")


def list_machine_bindings(conn):
    return conn.execute(
        "SELECT b.client_id, b.database_id, b.created_at "
        "FROM machine_binding b JOIN user u USING (database_id) "
        "WHERE b.retired_at IS NULL AND u.retired_at IS NULL ORDER BY b.client_id"
    ).fetchall()


def resolve_machine_client(conn, client_id: str) -> Optional[str]:
    """The database_id a machine client is bound to, or None."""
    row = conn.execute(
        "SELECT b.database_id FROM machine_binding b JOIN user u USING (database_id) "
        "WHERE b.client_id = ? AND b.retired_at IS NULL AND u.retired_at IS NULL",
        (client_id,),
    ).fetchone()
    return row[0] if row else None


def get_name(conn, database_id: str) -> Optional[str]:
    row = conn.execute(
        "SELECT name FROM account_name WHERE database_id = ?", (database_id,)
    ).fetchone()
    return row[0] if row else None


def set_name(conn, database_id: str, name: str) -> Optional[str]:
    """Give the account `name`, or with "" clear it. Returns the name as kept."""
    name = name.strip()
    if name and not _NAME.fullmatch(name):
        raise NameNotAllowed(f"A name is {NAME_RULE}.")
    with _tx(conn):
        if not name:
            conn.execute("DELETE FROM account_name WHERE database_id = ?", (database_id,))
            return None
        if conn.execute(
            "SELECT 1 FROM account_name WHERE name = ? AND database_id != ?", (name, database_id)
        ).fetchone():
            raise NameTaken(f"{name} is taken. Choose another.")
        conn.execute(
            "INSERT INTO account_name (database_id, name) VALUES (?, ?) "
            "ON CONFLICT(database_id) DO UPDATE SET name = excluded.name",
            (database_id, name),
        )
    return name


def learn_subject(conn, issuer: str, sub: str, email: str) -> None:
    """Record who an OIDC subject signed in as; a later sign-in replaces it."""
    with _tx(conn):
        conn.execute(
            "INSERT INTO subject_binding (issuer, sub, email, learned_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(issuer, sub) DO UPDATE SET email = excluded.email, "
            "learned_at = excluded.learned_at",
            (issuer, sub, _normalise_email(email), now_iso()),
        )


def resolve_subject(conn, issuer: str, sub: str) -> Optional[str]:
    """The email an OIDC subject last signed in as, or None."""
    row = conn.execute(
        "SELECT email FROM subject_binding WHERE issuer = ? AND sub = ?", (issuer, sub)
    ).fetchone()
    return row[0] if row else None


def resolve_subject_tenant(conn, issuer: str, sub: str) -> Optional[str]:
    """The active database_id an OIDC (issuer, sub) opens, or None.

    Checks claimed accounts first; if the subject has signed in before and its
    email's invitation is still unclaimed, claims it.
    """
    database_id = _account_database_id(conn, issuer, sub)
    if database_id is not None:
        return database_id
    email = resolve_subject(conn, issuer, sub)
    if email is None:
        return None
    return resolve_account(conn, issuer, sub, email)


def set_tenant_key(conn, name: str, secret: str) -> None:
    row = find_tenant(conn, name)
    blob = keycrypt.encrypt(secret.encode("utf-8"), row["database_id"], keycrypt.master_key())
    with _tx(conn):
        conn.execute(
            "INSERT INTO tenant_key (database_id, ciphertext, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(database_id) DO UPDATE SET ciphertext = excluded.ciphertext, "
            "updated_at = excluded.updated_at",
            (row["database_id"], blob, now_iso()),
        )


def get_tenant_key(conn, database_id: str) -> Optional[str]:
    paths.validate_database_id(database_id)
    row = conn.execute(
        "SELECT ciphertext FROM tenant_key k JOIN user u USING (database_id) "
        "WHERE k.database_id = ? AND u.retired_at IS NULL", (database_id,)
    ).fetchone()
    if not row:
        return None
    return keycrypt.decrypt(row[0], database_id, keycrypt.master_key()).decode("utf-8")
