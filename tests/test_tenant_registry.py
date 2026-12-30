"""Registry rules, path validators, tenant key custody, and the `mtg tenant` CLI."""

import importlib.util
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from mtg_collector.db import registry
from mtg_collector.tenancy import keycrypt, paths

# Purging lists the tenant's S3 objects; these tests are not about images.
pytestmark = pytest.mark.usefixtures("empty_image_store")

ULID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.delenv("MTGC_DB", raising=False)
    monkeypatch.delenv("MTGC_SHARED_DB", raising=False)
    monkeypatch.setenv("MTGC_MASTER_KEY", keycrypt.generate_master_key())
    monkeypatch.delenv("MTGC_MASTER_KEY_FILE", raising=False)
    return tmp_path


@pytest.fixture
def reg(home):
    conn = registry.open_registry()
    yield conn
    conn.close()


# --- paths ---------------------------------------------------------------

def test_database_id_must_be_uppercase_ulid():
    assert paths.validate_database_id(ULID) == ULID
    for bad in (ULID.lower(), ULID[:-1], ULID + "A", "../" + ULID, "", "8" + ULID[1:], ULID.replace("A", "U")):
        with pytest.raises(paths.InvalidDatabaseId):
            paths.validate_database_id(bad)


def test_new_database_ids_validate_and_differ():
    ids = {paths.new_database_id() for _ in range(50)}
    assert len(ids) == 50
    for i in ids:
        paths.validate_database_id(i)


def test_tenant_paths_refuse_names_and_traversal(home):
    assert paths.tenant_db_file(ULID) == home / "tenants" / f"{ULID}.sqlite"
    assert paths.tenant_files_dir(ULID) == home / "tenant-files" / ULID
    for f in (paths.tenant_db_file, paths.tenant_files_dir, paths.tenant_source_dir):
        with pytest.raises(paths.InvalidDatabaseId):
            f("alice")
        with pytest.raises(paths.InvalidDatabaseId):
            f("../../etc")


# --- registry rules ------------------------------------------------------

def test_database_id_check_is_in_the_schema(reg):
    with pytest.raises(sqlite3.IntegrityError):
        reg.execute("INSERT INTO user VALUES (?, 'abc', 'now', NULL, NULL)", (ULID.lower(),))


def test_one_active_tenant_per_email(reg):
    registry.create_tenant(reg, "A@Example.com")
    bob = registry.create_tenant(reg, "bob@example.com")
    with pytest.raises(registry.RegistryError, match="already invited"):
        registry.create_tenant(reg, "a@example.com")
    with pytest.raises(registry.RegistryError, match="already invited"):
        registry.add_identity(reg, bob, "a@example.com")
    with pytest.raises(registry.RegistryError, match="not an email"):
        registry.create_tenant(reg, "nobody")
    assert registry.resolve_identity(reg, " a@EXAMPLE.com ") is not None
    assert len(registry.list_tenants(reg)) == 2


def test_an_account_answers_to_its_id_and_to_every_invited_email(reg):
    i = registry.create_tenant(reg, "a@example.com")
    registry.add_identity(reg, i, "second@example.com")
    registry.add_identity(reg, i, "withdrawn@example.com")
    registry.remove_identity(reg, "withdrawn@example.com")
    for name in (i, "a@example.com", " Second@Example.com "):
        assert registry.find_tenant(reg, name)["database_id"] == i
    for name in ("withdrawn@example.com", "nobody@example.com", "nobody", i.lower()):
        with pytest.raises(registry.RegistryError, match="no active account"):
            registry.find_tenant(reg, name)

    registry.detach_tenant(reg, "second@example.com")
    for name in (i, "a@example.com", "second@example.com"):
        assert registry.find_detached(reg, name)["database_id"] == i
    with pytest.raises(registry.RegistryError, match="no detached account"):
        registry.find_detached(reg, "withdrawn@example.com")
    registry.purge_tenant(reg, "a@example.com")
    (row,) = registry.list_tenants(reg)
    assert sorted(row["emails"].split(", ")) == ["a@example.com", "second@example.com"]


def test_purge_never_chooses_between_two_accounts(reg):
    old = registry.create_tenant(reg, "a@example.com")
    registry.detach_tenant(reg, old)
    new = registry.create_tenant(reg, "a@example.com")
    with pytest.raises(registry.RegistryError) as e:
        registry.purge_tenant(reg, "a@example.com")
    assert old in str(e.value) and new in str(e.value)
    assert paths.tenant_db_file(old).exists() and paths.tenant_db_file(new).exists()
    registry.purge_tenant(reg, old)
    assert not paths.tenant_db_file(old).exists() and paths.tenant_db_file(new).exists()


def test_purged_requires_detached_in_schema(reg):
    i = registry.create_tenant(reg, "a@example.com")
    with pytest.raises(sqlite3.IntegrityError):
        reg.execute("UPDATE user SET purged_at = 'now' WHERE database_id = ?", (i,))


def test_purge_only_detached(reg, home):
    i = registry.create_tenant(reg, "a@example.com")
    with pytest.raises(registry.RegistryError, match="detach"):
        registry.purge_tenant(reg, "a@example.com")
    assert paths.tenant_db_file(i).exists()
    registry.detach_tenant(reg, "a@example.com")
    registry.purge_tenant(reg, "a@example.com")
    assert not paths.tenant_db_file(i).exists()
    row = reg.execute("SELECT * FROM user WHERE database_id = ?", (i,)).fetchone()
    assert registry.state(row) == "purged"


def test_create_makes_a_current_schema_file(reg):
    i = registry.create_tenant(reg, "a@example.com")
    from mtg_collector.db.schema import SCHEMA_VERSION
    c = sqlite3.connect(paths.tenant_db_file(i))
    assert c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == SCHEMA_VERSION


def test_detach_blocks_resolution_and_reattach_restores(reg):
    i = registry.create_tenant(reg, "a@example.com")
    registry.detach_tenant(reg, "a@example.com")
    assert registry.resolve_identity(reg, "a@example.com") is None
    registry.reattach_tenant(reg, "a@example.com")
    assert registry.resolve_identity(reg, "a@example.com") == i


def test_a_reused_email_gets_a_new_id_and_files(reg):
    old = registry.create_tenant(reg, "a@example.com")
    registry.detach_tenant(reg, "a@example.com")
    new = registry.create_tenant(reg, "a@example.com")
    assert new != old
    assert paths.tenant_db_file(new) != paths.tenant_db_file(old)
    # reattaching the old one collides with the new one's invitation
    with pytest.raises(registry.RegistryError):
        registry.reattach_tenant(reg, "a@example.com")
    assert registry.state(registry.accounts_named(reg, old)[0]) == "detached"
    assert registry.resolve_identity(reg, "a@example.com") == new


def _previous_build():
    """db/registry.py as the build before this one has it, copied whole."""
    path = Path(__file__).parent / "fixtures" / "registry_previous_build.py"
    spec = importlib.util.spec_from_file_location("registry_previous_build", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_previous_build_still_opens_a_registry_this_build_has_used(home):
    previous = _previous_build()
    active, detached, purged = (paths.new_database_id() for _ in range(3))
    with closing(previous.open_registry()) as old:
        for i, handle, retired, gone in ((active, "alice", None, None), (detached, "bobby", "t1", None),
                                         (purged, "carol", "t2", "t3")):
            old.execute("INSERT INTO user VALUES (?, ?, 'c', ?, ?)", (i, handle, retired, gone))
            old.execute("INSERT INTO user_identity (email, database_id, created_at, retired_at) "
                        "VALUES (?, ?, 'c', ?)", (f"{handle}@example.com", i, retired))
        old.execute("INSERT INTO machine_binding (client_id, database_id, created_at) VALUES ('bot', ?, 'c')",
                    (active,))
        # A later account under a detached one's handle, which the previous build allowed.
        namesake = paths.new_database_id()
        old.execute("INSERT INTO user VALUES (?, 'bobby', 'c', NULL, NULL)", (namesake,))
        version = old.execute("PRAGMA user_version").fetchone()[0]
        assert not old.execute("SELECT 1 FROM sqlite_master WHERE name = 'account_name'").fetchone()
    paths.ensure_private_dir(paths.tenant_db_file(detached).parent)
    paths.tenant_db_file(detached).touch()

    with closing(registry.open_registry(create=False)) as c:
        # The names table arrives in a registry already at this version, and records none.
        assert registry.set_name(c, active, "Alice") == "Alice"
        assert c.execute("PRAGMA user_version").fetchone()[0] == version
        assert registry.resolve_account(c, ISSUER, "u1", "alice@example.com") == active
        assert registry.resolve_machine_client(c, "bot") == active
        emails = {r["database_id"]: r["emails"] for r in registry.list_tenants(c)}
        assert emails == {active: "alice@example.com", detached: "bobby@example.com",
                          purged: "carol@example.com", namesake: None}
        assert registry.reattach_tenant(c, "bobby@example.com") == detached
        new = registry.create_tenant(c, "dave@example.com")

    with closing(previous.open_registry(create=False)) as old:
        assert {r["database_id"] for r in previous.list_tenants(old)} == {
            active, detached, purged, namesake, new}
        assert previous.resolve_account(old, ISSUER, "u1", "alice@example.com") == active
        assert previous.resolve_account(old, ISSUER, "u2", "bobby@example.com") == detached
        assert previous.resolve_account(old, ISSUER, "u3", "dave@example.com") == new


def test_a_name_is_unique_ignoring_capitals_and_can_be_changed_or_cleared(reg):
    a = registry.create_tenant(reg, "a@example.com")
    b = registry.create_tenant(reg, "b@example.com")
    assert registry.get_name(reg, a) is None
    assert registry.set_name(reg, a, " Jo_R-2 ") == "Jo_R-2"
    with pytest.raises(registry.NameTaken):
        registry.set_name(reg, b, "jo_r-2")
    # One's own name may change its capitals.
    assert registry.set_name(reg, a, "JO_R-2") == "JO_R-2"
    assert registry.set_name(reg, a, "") is None
    assert registry.set_name(reg, b, "jo_r-2") == "jo_r-2"
    assert registry.get_name(reg, a) is None


@pytest.mark.parametrize("name", ["a", "a" * 21, "two words", "Zoë", "a.b", "a\nb"])
def test_a_name_outside_the_rule_is_refused(reg, name):
    a = registry.create_tenant(reg, "a@example.com")
    with pytest.raises(registry.NameNotAllowed):
        registry.set_name(reg, a, name)
    assert registry.get_name(reg, a) is None


def test_a_detached_account_keeps_its_name_and_a_purged_one_frees_it(reg):
    a = registry.create_tenant(reg, "a@example.com")
    b = registry.create_tenant(reg, "b@example.com")
    registry.set_name(reg, a, "Sam")
    registry.detach_tenant(reg, a)
    with pytest.raises(registry.NameTaken):
        registry.set_name(reg, b, "sam")
    registry.purge_tenant(reg, a)
    assert registry.get_name(reg, a) is None
    assert registry.set_name(reg, b, "sam") == "sam"


def test_a_registry_without_the_handle_column_opens_and_takes_accounts(home):
    with closing(registry.open_registry()) as c:
        first = registry.create_tenant(c, "a@example.com")
        c.execute("DROP INDEX user_active_handle")
        c.execute("ALTER TABLE user DROP COLUMN handle")
        c.execute(f"PRAGMA user_version = {registry.WITHOUT_HANDLE_VERSION}")

    with closing(registry.open_registry(create=False)) as c:
        second = registry.create_tenant(c, "b@example.com")
        registry.detach_tenant(c, "a@example.com")
        registry.reattach_tenant(c, "a@example.com")
        assert registry.resolve_identity(c, "a@example.com") == first
        assert registry.resolve_identity(c, "b@example.com") == second


def test_registry_refuses_newer_version(home):
    registry.open_registry().close()
    # The second is a version that only a registry without the column may record.
    for version in (registry.WITHOUT_HANDLE_VERSION + 1, registry.WITHOUT_HANDLE_VERSION):
        c = sqlite3.connect(paths.registry_file())
        c.execute(f"PRAGMA user_version = {version}")
        c.close()
        with pytest.raises(registry.RegistryTooNewError):
            registry.open_registry()


def test_a_version_2_registry_gains_subject_bindings_and_keeps_its_tenants(reg):
    i = registry.create_tenant(reg, "a@example.com")
    reg.execute("DROP TABLE subject_binding")
    reg.execute("PRAGMA user_version = 2")
    tenants_before = [tuple(r) for r in reg.execute("SELECT * FROM user")]
    identities_before = [tuple(r) for r in reg.execute("SELECT * FROM user_identity")]

    with closing(registry.open_registry(create=False)) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == registry.REGISTRY_VERSION
        assert [tuple(r) for r in c.execute("SELECT * FROM user")] == tenants_before
        assert [tuple(r) for r in c.execute("SELECT * FROM user_identity")] == identities_before
        assert registry.resolve_identity(c, "a@example.com") == i

        assert registry.resolve_subject(c, "https://id.example", "u1") is None
        registry.learn_subject(c, "https://id.example", "u1", " A@Example.com ")
        assert registry.resolve_subject(c, "https://id.example", "u1") == "a@example.com"
        assert registry.resolve_subject(c, "https://other.example", "u1") is None
        with pytest.raises(registry.RegistryError, match="CHECK"):
            registry.learn_subject(c, "https://id.example", "", "a@example.com")


ISSUER = "https://id.example"


def test_a_version_4_registry_links_everyone_who_signed_in_to_their_account(reg):
    ids = {n: registry.create_tenant(reg, f"{n}@example.com") for n in ("alice", "bobby", "carol")}
    registry.learn_subject(reg, ISSUER, "u1", "alice@example.com")
    registry.learn_subject(reg, ISSUER, "u2", "bobby@example.com")
    registry.learn_subject(reg, ISSUER, "u3", "bobby@example.com")
    reg.execute("DROP INDEX user_identity_active_account")
    reg.execute("ALTER TABLE user_identity DROP COLUMN account_sub")
    reg.execute("ALTER TABLE user_identity DROP COLUMN account_issuer")
    reg.execute("PRAGMA user_version = 4")

    with closing(registry.open_registry(create=False)) as c:
        assert [(r["email"], r["claimed"], r["account_email"])
                for r in registry.list_identities(c)] == [
            ("alice@example.com", 1, "alice@example.com"), ("bobby@example.com", 0, None),
            ("carol@example.com", 0, None)]
        assert registry.resolve_account(c, ISSUER, "u1", "changed@example.com") == ids["alice"]
        # Two accounts had used Bobby's address, so the next one to come with it claims it.
        assert registry.resolve_account(c, ISSUER, "u3", "bobby@example.com") == ids["bobby"]
        assert registry.resolve_account(c, ISSUER, "u2", "bobby@example.com") is None
    with closing(registry.open_registry(create=False)) as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE user_identity SET account_issuer = ?, account_sub = 'u1' "
                      "WHERE email = 'carol@example.com'", (ISSUER,))
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE user_identity SET account_sub = 'u9' "
                      "WHERE email = 'carol@example.com'")


def test_an_account_claims_one_invitation_and_the_lifecycle_follows_it(reg):
    a, b = registry.create_tenant(reg, "a@example.com"), registry.create_tenant(reg, "b@example.com")
    assert registry.resolve_account(reg, ISSUER, "u1", " A@Example.com ") == a
    assert registry.resolve_account(reg, ISSUER, "u1", "b@example.com") == a
    assert registry.resolve_invitation(reg, "a@example.com") is None
    assert registry.resolve_invitation(reg, "b@example.com") == b
    assert registry.resolve_account(reg, "https://other.example", "u1", "a@example.com") is None

    registry.detach_tenant(reg, a)
    assert registry.resolve_account(reg, ISSUER, "u1", "a@example.com") is None
    registry.reattach_tenant(reg, a)
    assert registry.resolve_account(reg, ISSUER, "u1", "new@example.com") == a

    registry.remove_identity(reg, "a@example.com")
    assert registry.resolve_account(reg, ISSUER, "u1", "a@example.com") is None
    assert registry.resolve_account(reg, ISSUER, "u1", "b@example.com") == b


def test_tenant_refused_per_file_if_newer(reg):
    from mtg_collector.db.connection import SchemaTooNewError
    from mtg_collector.db.schema import SCHEMA_VERSION
    i = registry.create_tenant(reg, "a@example.com")
    c = sqlite3.connect(paths.tenant_db_file(i))
    c.execute("INSERT INTO schema_version (version, applied_at) VALUES (?, 'now')", (SCHEMA_VERSION + 1,))
    c.commit()
    c.close()
    with pytest.raises(SchemaTooNewError):
        registry.migrate_tenant(i)


def test_adopt_copies_and_leaves_source(reg, tmp_path):
    from mtg_collector.db.schema import init_db
    src = tmp_path / "collection.sqlite"
    c = sqlite3.connect(src)
    init_db(c)
    c.execute("INSERT INTO settings (key, value) VALUES ('marker', 'x')")
    c.commit()
    c.close()
    i = registry.adopt_database(reg, str(src), email="ryan@example.com")
    assert src.exists()
    t = sqlite3.connect(paths.tenant_db_file(i))
    assert t.execute("SELECT value FROM settings WHERE key='marker'").fetchone()[0] == "x"


def test_adopt_rejects_non_mtgc_file(reg, tmp_path):
    src = tmp_path / "other.sqlite"
    c = sqlite3.connect(src)
    c.execute("CREATE TABLE t (a)")
    c.commit()
    c.close()
    with pytest.raises(registry.RegistryError):
        registry.adopt_database(reg, str(src), email="ryan@example.com")
    assert reg.execute("SELECT count(*) FROM user").fetchone()[0] == 0
    assert not list(paths.tenants_dir().glob("*.sqlite*"))


# --- key custody ---------------------------------------------------------

def test_key_round_trips_and_is_not_stored_in_clear(reg, home):
    i = registry.create_tenant(reg, "a@example.com")
    secret = "sk-ant-SECRETSECRETSECRET"
    registry.set_tenant_key(reg, "a@example.com", secret)
    assert registry.get_tenant_key(reg, i) == secret
    reg.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for f in home.rglob("*"):
        if f.is_file():
            assert secret.encode() not in f.read_bytes(), f


def test_key_is_bound_to_its_tenant_and_master(reg, monkeypatch):
    a = registry.create_tenant(reg, "a@example.com")
    b = registry.create_tenant(reg, "bob@example.com")
    registry.set_tenant_key(reg, "a@example.com", "sk-one")
    blob = reg.execute("SELECT ciphertext FROM tenant_key WHERE database_id=?", (a,)).fetchone()[0]
    with pytest.raises(keycrypt.MasterKeyError):
        keycrypt.decrypt(blob, b, keycrypt.master_key())
    monkeypatch.setenv("MTGC_MASTER_KEY", keycrypt.generate_master_key())
    with pytest.raises(keycrypt.MasterKeyError):
        registry.get_tenant_key(reg, a)


def test_set_key_without_master_key_refuses(reg, monkeypatch):
    registry.create_tenant(reg, "a@example.com")
    monkeypatch.delenv("MTGC_MASTER_KEY")
    with pytest.raises(keycrypt.MasterKeyError):
        registry.set_tenant_key(reg, "a@example.com", "sk-x")


def test_purge_removes_key(reg):
    i = registry.create_tenant(reg, "a@example.com")
    registry.set_tenant_key(reg, "a@example.com", "sk-x")
    registry.detach_tenant(reg, "a@example.com")
    assert registry.get_tenant_key(reg, i) is None
    registry.purge_tenant(reg, "a@example.com")
    assert reg.execute("SELECT count(*) FROM tenant_key").fetchone()[0] == 0


# --- CLI -----------------------------------------------------------------

def _mtg(home, *args, stdin=None):
    env = dict(os.environ, MTGC_HOME=str(home))
    return subprocess.run(
        [sys.executable, "-m", "mtg_collector", *args],
        env=env, input=stdin, capture_output=True, text=True, timeout=60,
    )


def test_cli_lifecycle_and_key_never_printed(home):
    secret = "sk-ant-CLISECRET"
    steps = [
        (("tenant", "create", "A@x.io"), None),
        (("tenant", "identity", "add", "a@x.io", "b@x.io"), None),
        (("tenant", "identity", "list", "b@x.io"), None),
        (("tenant", "set-key", "b@x.io"), secret + "\n"),
        (("tenant", "list"), None),
        (("tenant", "migrate", "--all"), None),
        (("tenant", "detach", "a@x.io"), None),
        (("tenant", "reattach", "a@x.io"), None),
        (("tenant", "detach", "b@x.io"), None),
        # purge lists the tenant's S3 objects: tests/integration/test_image_store.py
    ]
    for args, stdin in steps:
        r = _mtg(home, *args, stdin=stdin)
        assert r.returncode == 0, (args, r.stderr)
        assert secret not in r.stdout + r.stderr


def test_cli_commands_take_an_id(home):
    assert _mtg(home, "tenant", "create", "a@x.io").returncode == 0
    database_id = _mtg(home, "tenant", "list").stdout.splitlines()[1].split()[0]
    for args in (("migrate", database_id), ("set-key", database_id), ("identity", "add", database_id, "b@x.io"),
                 ("identity", "list", database_id), ("machine", "add", database_id, "bot"),
                 ("detach", database_id), ("reattach", database_id)):
        r = _mtg(home, "tenant", *args, stdin="sk-x\n")
        assert r.returncode == 0, (args, r.stderr)
    listed = _mtg(home, "tenant", "list").stdout.splitlines()[1]
    assert listed.split()[0] == database_id and "a@x.io" in listed and "b@x.io" in listed
    assert _mtg(home, "tenant", "identity", "list", "nobody@x.io").returncode == 1


def test_cli_purge_needs_matching_confirm(home):
    assert _mtg(home, "tenant", "create", "a@x.io").returncode == 0
    assert _mtg(home, "tenant", "detach", "a@x.io").returncode == 0
    r = _mtg(home, "tenant", "purge", "a@x.io", "--confirm", "b@x.io")
    assert r.returncode == 1 and "confirm" in r.stderr


def test_cli_migrate_requires_an_account_or_all(home):
    assert _mtg(home, "tenant", "migrate").returncode != 0


def test_cli_error_is_nonzero(home):
    r = _mtg(home, "tenant", "detach", "nobody")
    assert r.returncode == 1 and "no active account" in r.stderr


def test_cli_list_says_when_there_is_no_master_key(home, monkeypatch):
    assert _mtg(home, "tenant", "create", "a@x.io").returncode == 0
    monkeypatch.delenv("MTGC_MASTER_KEY")
    r = _mtg(home, "tenant", "list")
    assert r.returncode == 0, r.stderr
    notice, header = r.stdout.splitlines()[:2]
    assert "no master key" in notice and "set-key` will fail" in notice
    assert header.startswith("DATABASE_ID")


def test_cli_list_prints_no_notice_with_a_master_key(home):
    assert _mtg(home, "tenant", "create", "a@x.io").returncode == 0
    r = _mtg(home, "tenant", "list")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("DATABASE_ID")


def test_cli_list_says_no_master_key_with_no_tenants(home, monkeypatch):
    monkeypatch.delenv("MTGC_MASTER_KEY")
    r = _mtg(home, "tenant", "list")
    assert r.returncode == 0, r.stderr
    notice, rest = r.stdout.splitlines()
    assert "no master key" in notice and rest == "no tenants"


def test_cli_list_survives_an_unreadable_key_file_without_echoing_it(home, monkeypatch):
    # A key pasted where its file's path belongs must not come back in the notice.
    misplaced = keycrypt.generate_master_key()
    monkeypatch.delenv("MTGC_MASTER_KEY")
    monkeypatch.setenv("MTGC_MASTER_KEY_FILE", misplaced)
    r = _mtg(home, "tenant", "list")
    assert r.returncode == 0, r.stderr
    assert "cannot read MTGC_MASTER_KEY_FILE" in r.stdout
    assert misplaced not in r.stdout + r.stderr


def test_cli_list_survives_a_non_ascii_key_file_without_echoing_it(home, monkeypatch):
    key_file = home / "master.key"
    key_file.write_bytes("s\u00e9cret-bytes".encode("utf-8"))
    monkeypatch.delenv("MTGC_MASTER_KEY")
    monkeypatch.setenv("MTGC_MASTER_KEY_FILE", str(key_file))
    r = _mtg(home, "tenant", "list")
    assert r.returncode == 0, r.stderr
    assert "cannot read MTGC_MASTER_KEY_FILE: not ASCII text" in r.stdout
    assert "cret-bytes" not in r.stdout + r.stderr
    assert str(key_file) not in r.stdout + r.stderr


def test_create_registers_the_lake_key_in_the_same_act(reg):
    from mtg_collector.lake import keys
    i = registry.create_tenant(reg, "ryan@example.com")
    assert keys.state(reg, i) == "active"


def test_adopt_registers_the_lake_key_in_the_same_act(reg, tmp_path):
    from mtg_collector.db.schema import init_db
    from mtg_collector.lake import keys
    src = tmp_path / "collection.sqlite"
    c = sqlite3.connect(src)
    init_db(c)
    c.commit()
    c.close()
    i = registry.adopt_database(reg, str(src), email="ryan@example.com")
    assert keys.state(reg, i) == "active"


def test_a_refused_adopt_leaves_no_key_state(reg, tmp_path):
    src = tmp_path / "other.sqlite"
    c = sqlite3.connect(src)
    c.execute("CREATE TABLE t (a)")
    c.commit()
    c.close()
    with pytest.raises(registry.RegistryError):
        registry.adopt_database(reg, str(src), email="ryan@example.com")
    assert reg.execute("SELECT count(*) FROM lake_tenant_key").fetchone()[0] == 0
