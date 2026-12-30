"""The control plane: which tenants exist, who may reach them, and their secrets.

`registry.sqlite` holds six tables and no tenant data. `user` maps a handle —
a human label, reusable once retired — to an opaque `database_id`, and the
database_id is the only thing any path is ever built from (see
`mtg_collector.tenancy.paths`). `user_identity` invites a verified email to one
database_id; the first OIDC account to sign in with it claims it, and from then on
that account's `(issuer, sub)` decides, whatever its email becomes. `tenant_key` holds a tenant's encrypted secret. `lake_tenant_key`
holds whether that tenant's lake key may still be derived. `subject_binding`
remembers which email an OIDC `(issuer, sub)` signed in as, for access tokens
that carry no email; it names no tenant, `user_identity` decides that. `machine_binding`
binds a client_credentials client id to one database_id, for reads only.

Rules live in the schema as CHECKs and partial unique indexes, not only in the
functions below, so a hand-written INSERT cannot break them.

Lifecycle: create -> active; detach -> retired (files stay, nobody can reach
them); reattach -> active again; purge -> files and key gone, row kept. A purged
row is never deleted: its database_id stays spent, and the handle may be given
to a new tenant with a new database_id and so a new set of files.
"""

import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Optional

from mtg_collector.lake import keys as lake_keys
from mtg_collector.tenancy import keycrypt, paths
from mtg_collector.utils import now_iso

REGISTRY_VERSION = 5

REGISTRY_SQL = """
CREATE TABLE IF NOT EXISTS user (
    database_id TEXT PRIMARY KEY
        CHECK (length(database_id) = 26
               AND database_id NOT GLOB '*[^0-9A-HJKMNP-TV-Z]*'
               AND substr(database_id, 1, 1) <= '7'),
    handle      TEXT NOT NULL
        CHECK (length(handle) BETWEEN 3 AND 32
               AND handle GLOB '[a-z]*'
               AND handle NOT GLOB '*[^a-z0-9-]*'
               AND handle NOT GLOB '*-'),
    created_at  TEXT NOT NULL,
    retired_at  TEXT,
    purged_at   TEXT,
    CHECK (purged_at IS NULL OR retired_at IS NOT NULL)
);

-- One active tenant per handle; retired and purged rows keep theirs, unclaimed.
CREATE UNIQUE INDEX IF NOT EXISTS user_active_handle
    ON user(handle) WHERE retired_at IS NULL;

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


class RegistryError(Exception):
    """A registry rule refused the operation."""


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
        conn.execute(f"PRAGMA user_version = {REGISTRY_VERSION}")
    return conn


def _add_account_columns(conn) -> None:
    with _tx(conn):
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(user_identity)")}
        if "account_sub" not in columns:
            for statement in ACCOUNT_COLUMNS_SQL:
                conn.execute(statement)
        conn.execute(ACCOUNT_INDEX_SQL)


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


def find_tenant(conn, handle: str):
    """The active tenant a handle names."""
    paths.validate_handle(handle)
    row = conn.execute(
        "SELECT * FROM user WHERE handle = ? AND retired_at IS NULL", (handle,)
    ).fetchone()
    if not row:
        raise RegistryError(f"no active tenant with handle {handle!r}")
    return row


def find_detached(conn, handle: str):
    """The most recently detached, unpurged tenant a handle named."""
    paths.validate_handle(handle)
    row = conn.execute(
        "SELECT * FROM user WHERE handle = ? AND retired_at IS NOT NULL AND purged_at IS NULL "
        "ORDER BY retired_at DESC, database_id DESC LIMIT 1", (handle,)
    ).fetchone()
    if not row:
        raise RegistryError(f"no detached tenant with handle {handle!r}")
    return row


def _normalise_email(email: str) -> str:
    return email.strip().lower()


def state(row) -> str:
    if row["purged_at"]:
        return "purged"
    return "detached" if row["retired_at"] else "active"


def list_tenants(conn):
    return conn.execute(
        "SELECT u.*, (SELECT count(*) FROM user_identity i "
        "             WHERE i.database_id = u.database_id AND i.retired_at IS NULL) AS identities, "
        "       EXISTS (SELECT 1 FROM tenant_key k WHERE k.database_id = u.database_id) AS has_key "
        "FROM user u ORDER BY u.created_at, u.database_id"
    ).fetchall()


def create_tenant(conn, handle: str, *, init_files: bool = True) -> str:
    """Register a new tenant and create its empty database. Returns its database_id."""
    paths.validate_handle(handle)
    database_id = paths.new_database_id()
    db_file = paths.tenant_db_file(database_id)
    paths.ensure_private_dir(db_file.parent)
    with _tx(conn):
        conn.execute(
            "INSERT INTO user (database_id, handle, created_at) VALUES (?, ?, ?)",
            (database_id, handle, now_iso()),
        )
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


def rename_tenant(conn, handle: str, new_handle: str) -> None:
    paths.validate_handle(new_handle)
    row = find_tenant(conn, handle)
    with _tx(conn):
        conn.execute(
            "UPDATE user SET handle = ? WHERE database_id = ?", (new_handle, row["database_id"])
        )


def detach_tenant(conn, handle: str) -> str:
    """Make the tenant unreachable. Files stay; identities are retired with it."""
    row = find_tenant(conn, handle)
    ts = now_iso()
    with _tx(conn):
        conn.execute("UPDATE user SET retired_at = ? WHERE database_id = ?", (ts, row["database_id"]))
        conn.execute(
            "UPDATE user_identity SET retired_at = ? WHERE database_id = ? AND retired_at IS NULL",
            (ts, row["database_id"]),
        )
    return row["database_id"]


def reattach_tenant(conn, handle: str, *, as_handle: Optional[str] = None) -> str:
    """Bring a detached tenant back, with the identities that went with it."""
    row = find_detached(conn, handle)
    new_handle = as_handle or handle
    paths.validate_handle(new_handle)
    if not paths.tenant_db_file(row["database_id"]).exists():
        raise RegistryError(f"tenant {row['database_id']} has no database file to reattach")
    with _tx(conn):
        conn.execute(
            "UPDATE user SET retired_at = NULL, handle = ? WHERE database_id = ?",
            (new_handle, row["database_id"]),
        )
        conn.execute(
            "UPDATE user_identity SET retired_at = NULL "
            "WHERE database_id = ? AND retired_at = ?",
            (row["database_id"], row["retired_at"]),
        )
    return row["database_id"]


def purge_tenant(conn, handle: str) -> str:
    """Delete a detached tenant's files and key. The registry row stays, spent."""
    try:
        row = find_detached(conn, handle)
    except RegistryError:
        find_tenant(conn, handle)  # raises "no tenant" if the handle names nothing at all
        raise RegistryError(f"tenant {handle!r} is active; detach it before purging")
    database_id = row["database_id"]
    with _tx(conn):
        conn.execute("UPDATE user SET purged_at = ? WHERE database_id = ?", (now_iso(), database_id))
        conn.execute("DELETE FROM tenant_key WHERE database_id = ?", (database_id,))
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


def adopt_database(conn, handle: str, source: str) -> str:
    """Register an existing database file as a new tenant. The source is copied, not moved."""
    from mtg_collector.db.connection import file_schema_version, refuse_if_newer

    paths.validate_handle(handle)
    if not os.path.isfile(source):
        raise RegistryError(f"no such database: {source}")
    database_id = paths.new_database_id()
    dest = paths.tenant_db_file(database_id)
    paths.ensure_private_dir(dest.parent)
    with _tx(conn):
        conn.execute(
            "INSERT INTO user (database_id, handle, created_at) VALUES (?, ?, ?)",
            (database_id, handle, now_iso()),
        )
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


def add_identity(conn, handle: str, email: str) -> None:
    email = _normalise_email(email)
    row = find_tenant(conn, handle)
    with _tx(conn):
        conn.execute(
            "INSERT INTO user_identity (email, database_id, created_at) VALUES (?, ?, ?)",
            (email, row["database_id"], now_iso()),
        )


def remove_identity(conn, email: str) -> None:
    email = _normalise_email(email)
    with _tx(conn):
        n = conn.execute(
            "UPDATE user_identity SET retired_at = ? WHERE email = ? AND retired_at IS NULL",
            (now_iso(), email),
        ).rowcount
        if n == 0:
            raise RegistryError(f"no active identity {email!r}")


def list_identities(conn, handle: Optional[str] = None):
    sql = (
        "SELECT i.email, u.handle, i.database_id, i.created_at, "
        "       i.account_sub IS NOT NULL AS claimed, s.email AS account_email "
        "FROM user_identity i JOIN user u USING (database_id) "
        "LEFT JOIN subject_binding s ON s.issuer = i.account_issuer AND s.sub = i.account_sub "
        "WHERE i.retired_at IS NULL AND u.retired_at IS NULL"
    )
    args: tuple = ()
    if handle:
        sql += " AND u.handle = ?"
        args = (handle,)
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


def add_machine_binding(conn, handle: str, client_id: str) -> None:
    row = find_tenant(conn, handle)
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
        "SELECT b.client_id, u.handle, b.database_id, b.created_at "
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


def set_tenant_key(conn, handle: str, secret: str) -> None:
    row = find_tenant(conn, handle)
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
