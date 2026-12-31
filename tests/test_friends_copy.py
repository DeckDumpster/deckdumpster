"""Each person's file of friends' cards (db/friends_copy.py), with the real
materializer on real files."""

import contextlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from mtg_collector.db import friends_copy, registry, schema, sharing
from mtg_collector.tenancy import keycrypt, paths, upgrade

pytestmark = pytest.mark.usefixtures("empty_image_store")

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    monkeypatch.delenv("MTGC_DB", raising=False)
    monkeypatch.delenv("MTGC_SHARED_DB", raising=False)
    monkeypatch.delenv("MTGC_FRIENDS_COPY_ACCOUNTS", raising=False)
    monkeypatch.delenv("DUMPSTER_OTLP_METRICS_ENDPOINT", raising=False)
    monkeypatch.setenv("MTGC_MASTER_KEY", keycrypt.generate_master_key())
    return tmp_path


@pytest.fixture
def reg(home):
    conn = registry.open_registry()
    yield conn
    conn.close()


def turn_on(monkeypatch, *ids):
    monkeypatch.setenv("MTGC_FRIENDS_COPY_ACCOUNTS", ",".join(ids))


def allow(owner, viewer, allowed=True):
    with contextlib.closing(sharing.open_sharing()) as rows:
        sharing.set_permission(rows, owner, viewer, allowed)


@contextlib.contextmanager
def tenant(database_id):
    with contextlib.closing(sqlite3.connect(paths.tenant_db_file(database_id), timeout=30)) as c:
        with c:
            yield c


def add_copy(conn, printing="p1", **columns):
    row = {"printing_id": printing, "finish": "nonfoil", "acquired_at": "2024-01-01T00:00:00Z",
           "source": "manual", **columns}
    names = ", ".join(row)
    marks = ", ".join("?" * len(row))
    return conn.execute(
        f"INSERT INTO collection ({names}) VALUES ({marks})", tuple(row.values())).lastrowid


def hold_in_deck(conn, copy_id, deck="d"):
    deck_id = conn.execute(
        "INSERT INTO decks (name, created_at, updated_at) VALUES (?, 'now', 'now')", (deck,)).lastrowid
    conn.execute("INSERT INTO deck_cards (deck_id, printing_id, collection_id) VALUES (?, 'p1', ?)",
                 (deck_id, copy_id))


def has_log(database_id):
    with tenant(database_id) as c:
        return c.execute(
            "SELECT count(*) FROM sqlite_master WHERE name LIKE 'materializer%'").fetchone()[0] > 0


@contextlib.contextmanager
def materializer():
    """The program, as `mtg friends-copy run` starts it, killed at the end."""
    paths.ensure_private_dir(friends_copy.copies_dir())
    assert friends_copy.sync() == []
    proc = subprocess.Popen(
        [friends_copy.PROGRAM, "run", str(paths.home() / friends_copy.DECLARATION.name)])
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait(timeout=30)


def settle():
    """Wait (inside compare_copies) until every copy matches its source."""
    results = friends_copy.compare_copies()
    assert all(r.ok for r in results), [str(r) for r in results]
    return results


def copied(viewer, table, columns="*", owner=None):
    file = friends_copy.copies_dir() / f"{viewer}.sqlite"
    with contextlib.closing(sqlite3.connect(f"file:{file}?mode=ro", uri=True)) as c:
        where = " WHERE owner = ?" if owner else ""
        return sorted(c.execute(f"SELECT {columns} FROM {table}{where}",
                                (owner,) if owner else ()).fetchall())


def metrics_reply(*ages):
    """What the metrics store answers the alarm's query with."""
    return json.dumps({"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": {"view": "friends_cards"}, "value": [1, str(age)]} for age in ages]}})


def pair(reg):
    return tuple(registry.create_tenant(reg, f"{n}@example.com") for n in ("ann", "ben"))


# --- what travels ---------------------------------------------------------

def test_only_the_declared_facts_of_owned_and_listed_cards_travel(reg, monkeypatch):
    ann, ben = pair(reg)
    turn_on(monkeypatch, ann)
    allow(ann, ben)
    with tenant(ann) as c:
        order = c.execute(
            "INSERT INTO orders (order_number, seller_name, order_date, notes, created_at) "
            "VALUES ('SECRET-ORDER', 'SECRET-SELLER', '2001-02-03', 'SECRET-ORDERNOTE', 'now')").lastrowid
        binder = c.execute("INSERT INTO binders (name, created_at, updated_at) "
                           "VALUES ('SECRET-BINDER', 'now', 'now')").lastrowid
        box = c.execute("INSERT INTO boxes (name, created_at, updated_at) "
                        "VALUES ('SECRET-BOX', 'now', 'now')").lastrowid
        cube = c.execute("INSERT INTO cubes (name, created_at, updated_at) "
                         "VALUES ('SECRET-CUBE', 'now', 'now')").lastrowid
        secrets = {"purchase_price": 1234.5, "notes": "SECRET-NOTE", "tags": "SECRET-TAG",
                   "source_image": "SECRET-PHOTO.jpg", "acquired_at": "1999-09-09T09:09:09Z",
                   "source": "SECRET-SOURCE", "order_id": order, "sale_price": 9.5}
        plain = add_copy(c, "p1", **secrets)
        foil = add_copy(c, "p2", finish="foil", condition="Damaged", language="Japanese",
                        status="listed", binder_id=binder)
        proxy = add_copy(c, "p3", proxy=1, box_id=box)
        coming = add_copy(c, "p4", status="ordered")
        for status in ("sold", "traded", "gifted", "lost", "removed"):
            add_copy(c, "gone", status=status)
        hold_in_deck(c, plain, "SECRET-DECK")
        c.execute("INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, ?)", (coming, cube))

    with materializer():
        settle()
        assert copied(ben, "collection") == [
            (ann, plain, "Near Mint", "nonfoil", "English", 0, "p1", 0),
            (ann, foil, "Damaged", "foil", "Japanese", 1, "p2", 1),
            (ann, proxy, "Near Mint", "proxy", "English", 0, "p3", 1),
        ]
        assert [r[2] for r in copied(ben, "deck_cards")] == [plain]
        # A hold on a copy still on order travels as its bare number.
        assert copied(ben, "cube_copies") == [(ann, coming)]
        # An account that is on is also copied into its own file.
        assert copied(ann, "collection") == copied(ben, "collection")
        columns = {t: {r[1] for r in copied_info(ben, t)} for t in friends_copy.logged_tables()}
        assert columns == {
            "collection": {"owner", "id", "printing", "finish", "condition", "language", "listed",
                           "stowed"},
            "deck_cards": {"owner", "id", "copy_id"},
            "cube_copies": {"owner", "collection_id"},
        }
        everything = b"".join(p.read_bytes() for p in friends_copy.copies_dir().iterdir())
        with tenant(ann) as c:
            log = " ".join(r[0] or "" for r in c.execute("SELECT now FROM materializer_log"))
    for secret in (b"SECRET", b"1999-09-09", b"2001-02-03"):
        assert secret not in everything
        assert secret.decode() not in log


def copied_info(viewer, table):
    with contextlib.closing(sqlite3.connect(friends_copy.copies_dir() / f"{viewer}.sqlite")) as c:
        return c.execute(f"PRAGMA table_info({table})").fetchall()


def test_a_change_and_a_withdrawn_permission_reach_the_copy(reg, monkeypatch):
    ann, ben = pair(reg)
    turn_on(monkeypatch, ann)
    allow(ann, ben)
    with tenant(ann) as c:
        card = add_copy(c)
    with materializer():
        settle()
        with tenant(ann) as c:
            c.execute("UPDATE collection SET status = 'sold' WHERE id = ?", (card,))
        settle()
        assert copied(ben, "collection") == []
        allow(ann, ben, False)
        settle()
        assert not (friends_copy.copies_dir() / f"{ben}.sqlite").exists()


# --- which accounts are on ------------------------------------------------

def test_the_setting_is_empty_unless_set(reg):
    ann, ben = pair(reg)
    allow(ann, ben)
    assert friends_copy.sync() == []
    assert not has_log(ann)
    assert friends_copy.check(metrics_reply()) == []


def test_turning_an_account_off_removes_its_log(reg, monkeypatch):
    ann, ben = pair(reg)
    turn_on(monkeypatch, ann)
    friends_copy.sync()
    assert has_log(ann) and not has_log(ben)
    turn_on(monkeypatch, ben)
    friends_copy.sync()
    assert has_log(ben) and not has_log(ann)


def test_a_closed_account_is_off_even_when_named(reg, monkeypatch):
    ann, _ = pair(reg)
    registry.detach_tenant(reg, ann)
    turn_on(monkeypatch, ann)
    assert friends_copy.accounts_on() == set()
    assert friends_copy.sync() == []
    assert not has_log(ann)


def test_a_name_that_is_no_account_is_an_error(reg, monkeypatch):
    turn_on(monkeypatch, "01ARZ3NDEKTSV4RRFFQ69G5FAV")
    with pytest.raises(friends_copy.FriendsCopyError, match="no such account"):
        friends_copy.sync()


def test_a_file_that_came_back_without_its_log_gets_it_again(reg, monkeypatch):
    ann, _ = pair(reg)
    turn_on(monkeypatch, ann)
    friends_copy.sync()
    subprocess.run([friends_copy.PROGRAM, "remove", str(paths.home() / "friends_cards.toml"), ann],
                   check=True, timeout=60)
    assert friends_copy.check(metrics_reply(0)) == []
    assert has_log(ann)


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
def test_a_migration_that_rebuilds_a_logged_table_ends_with_the_triggers(reg, monkeypatch, on):
    ann, _ = pair(reg)
    if on:
        turn_on(monkeypatch, ann)
        friends_copy.sync()

    def rebuild(conn):
        made = [r[0] for r in conn.execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name = 'deck_cards' AND sql IS NOT NULL "
            "AND name NOT LIKE 'materializer%' ORDER BY type != 'table'")]
        conn.execute("DROP TABLE deck_cards")
        for sql in made:
            conn.execute(sql)

    monkeypatch.setattr(schema, "_migrate_v73_to_v74", rebuild)
    with tenant(ann) as c:
        c.execute("DELETE FROM schema_version")
        c.execute("INSERT INTO schema_version VALUES (73, 'now')")
    registry.migrate_tenant(ann)

    with tenant(ann) as c:
        triggers = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'deck_cards' "
            "AND name LIKE 'materializer%'")}
    assert triggers == ({f"materializer_deck_cards_{e}" for e in "iud"} if on else set())
    assert has_log(ann) == on


def test_the_previous_release_opens_and_writes_a_file_with_the_log(reg, monkeypatch, tmp_path):
    """tests/fixtures/previous-release.tar.gz is the release before this one (cf572203)."""
    ann, _ = pair(reg)
    turn_on(monkeypatch, ann)
    old = tmp_path / "previous"
    with tarfile.open(REPO_ROOT / "tests" / "fixtures" / "previous-release.tar.gz") as tf:
        tf.extractall(old, filter="data")
    def old_release(statements):
        script = f"""
import mtg_collector
from mtg_collector.db import connection, registry
from mtg_collector.db.models import CollectionEntry, CollectionRepository
assert mtg_collector.__file__.startswith({str(old)!r}), mtg_collector.__file__
{statements}"""
        run = subprocess.run(
            [sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True,
            timeout=120,
            env={**os.environ, "PYTHONPATH": str(old), "MTGC_FRIENDS_COPY_ACCOUNTS": ""})
        assert run.returncode == 0, run.stderr

    # The old release makes the file, so a later schema never makes it too new for it.
    for file in paths.tenants_dir().glob(f"{ann}.sqlite*"):
        file.unlink()
    old_release(f"registry.migrate_tenant({ann!r})")
    friends_copy.sync()
    old_release(f"""
registry.migrate_tenant({ann!r})
conn = connection.open_connection({str(paths.tenant_db_file(ann))!r})
conn.execute("PRAGMA foreign_keys = OFF")
repo = CollectionRepository(conn)
kept = repo.add(CollectionEntry(id=None, printing_id="p1", finish="foil"))
gone = repo.add(CollectionEntry(id=None, printing_id="p2", finish="foil"))
repo.delete_with_lineage(gone)
conn.commit()
""")
    assert has_log(ann)
    with tenant(ann) as c:
        logged = c.execute("SELECT count(*) FROM materializer_log WHERE source = 'collection'")
        assert logged.fetchone()[0] >= 3
    with materializer():
        settle()
        assert [r[1] for r in copied(ann, "collection")] == [1]


# --- closing and deleting -------------------------------------------------

def test_closing_and_deleting_remove_the_cards_everywhere(reg, monkeypatch):
    ann, ben = pair(reg)
    turn_on(monkeypatch, ann, ben)
    for owner, viewer in ((ann, ben), (ben, ann)):
        allow(owner, viewer)
        with tenant(owner) as c:
            add_copy(c)
    with materializer():
        settle()
        registry.detach_tenant(reg, ann)
        assert not (friends_copy.copies_dir() / f"{ann}.sqlite").exists()
        assert copied(ben, "collection", "owner") == [(ben,)]
        assert not has_log(ann)
        registry.purge_tenant(reg, ann)
    assert not paths.tenant_db_file(ann).exists()


def test_the_program_stops_cleanly_when_the_container_is_told_to(reg, monkeypatch):
    ann, _ = pair(reg)
    turn_on(monkeypatch, ann)
    with tenant(ann) as c:
        add_copy(c)
    proc = subprocess.Popen([sys.executable, "-m", "mtg_collector", "friends-copy", "run"],
                            cwd=REPO_ROOT)
    try:
        settle()
        proc.terminate()
        assert proc.wait(timeout=30) == 0
    finally:
        proc.kill()


def test_neither_is_reported_done_while_the_materializer_is_stopped(reg, monkeypatch):
    ann, ben = pair(reg)
    turn_on(monkeypatch, ann)
    allow(ann, ben)
    with tenant(ann) as c:
        add_copy(c)
    with materializer():
        settle()
    monkeypatch.setattr(friends_copy, "GONE_TIMEOUT_S", 0)
    stopped = r"(?s)not done.*Start the materializer.*run the same command again"
    with pytest.raises(registry.RegistryError, match=stopped):
        registry.detach_tenant(reg, ann)
    # Closed already, so nothing more is copied; only the report waits.
    assert registry.state(registry.accounts_named(reg, ann)[0]) == "detached"
    with pytest.raises(registry.RegistryError, match=stopped):
        registry.detach_tenant(reg, ann)
    with pytest.raises(registry.RegistryError, match=stopped):
        registry.purge_tenant(reg, ann)
    with pytest.raises(registry.RegistryError, match=stopped):
        upgrade.rollback_legacy(reg, ann)
    assert paths.tenant_db_file(ann).exists()

    monkeypatch.setattr(friends_copy, "GONE_TIMEOUT_S", 60)
    with materializer():
        registry.detach_tenant(reg, ann)
        registry.purge_tenant(reg, ann)
    assert not paths.tenant_db_file(ann).exists()


# --- the alarm and the nightly comparison ---------------------------------

@pytest.mark.parametrize("readings, said", [
    ([0.0, 61.0, 2.0], "waited 61 s"),
    ([], "silent"),
    ([0.0, 59.0], None),
], ids=["waiting", "silent", "well"])
def test_the_alarm(reg, monkeypatch, readings, said):
    ann, _ = pair(reg)
    turn_on(monkeypatch, ann)
    problems = friends_copy.check(metrics_reply(*readings))
    assert problems == [] if said is None else (len(problems) == 1 and said in problems[0])


def test_the_alarm_script_hands_the_stores_reply_to_the_instance(tmp_path):
    for name, body in (("curl", f"printf '%s' '{metrics_reply(61)}'"),
                       ("podman", f'echo "$@" > {tmp_path}/argv; cat > {tmp_path}/stdin')):
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n")
        (tmp_path / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": str(tmp_path),
           "MTGC_STORE_ROOT": ""}
    subprocess.run(["bash", str(REPO_ROOT / "deploy" / "materializer-check.sh"), "rig"],
                   env=env, check=True, timeout=60)
    assert (tmp_path / "stdin").read_text() == metrics_reply(61)
    assert (tmp_path / "argv").read_text().split() == [
        "exec", "-i", "systemd-mtgc-materializer-rig", "mtg", "friends-copy", "check"]


def test_the_comparison_counts_what_differs_and_names_no_card(reg, monkeypatch):
    ann, ben = pair(reg)
    turn_on(monkeypatch, ann)
    allow(ann, ben)
    with tenant(ann) as c:
        first, second = add_copy(c, "p1"), add_copy(c, "p2")
    with materializer():
        assert len(settle()) == 2
    monkeypatch.setattr(friends_copy, "SETTLE_TIMEOUT_S", 0)
    with contextlib.closing(sqlite3.connect(friends_copy.copies_dir() / f"{ben}.sqlite")) as c, c:
        c.execute("DELETE FROM collection WHERE id = ?", (first,))
        c.execute("UPDATE collection SET finish = 'foil' WHERE id = ?", (second,))
        c.execute("INSERT INTO collection (owner, id, printing) VALUES (?, 99, 'p9')", (ann,))
    (friends_copy.copies_dir() / f"{ann}.sqlite").unlink()
    said = {r.viewer: str(r) for r in friends_copy.compare_copies()}
    assert said[ben] == f"DIFFERS copy={ben} owner={ann} missing=1 extra=1 different=1"
    assert said[ann] == f"DIFFERS copy={ann} owner={ann} missing=2 extra=0 different=0 no-copy"


def test_the_comparison_reads_files_that_are_still_being_made(reg, monkeypatch):
    """Both files exist, empty, before the tables do."""
    ann, _ = pair(reg)
    turn_on(monkeypatch, ann)
    monkeypatch.setattr(friends_copy, "SETTLE_TIMEOUT_S", 0)
    paths.ensure_private_dir(friends_copy.copies_dir())
    sqlite3.connect(friends_copy.copies_dir() / f"{ann}.sqlite").close()
    sqlite3.connect(paths.sharing_file()).close()
    assert [str(r) for r in friends_copy.compare_copies()] == [
        f"DIFFERS copy={ann} owner={ann} missing=0 extra=0 different=0 no-copy"]


# --- rules on the source --------------------------------------------------

def test_no_statement_replaces_rows_of_a_logged_table():
    """REPLACE removes a row without its delete trigger, so no copy would hear of it."""
    replace = re.compile(
        r"\b(?:REPLACE\s+INTO|(?:INSERT|UPDATE)\s+OR\s+REPLACE(?:\s+INTO)?)\s+"
        r"[\"'`\[]?(?:main\.)?([\w{}]+)", re.IGNORECASE)
    logged = friends_copy.logged_tables()
    assert logged == {"collection", "deck_cards", "cube_copies"}
    for form in ("REPLACE INTO collection", "insert or replace into deck_cards",
                 "UPDATE OR REPLACE cube_copies"):
        assert replace.search(form).group(1) in logged
    found = [
        f"{path.relative_to(REPO_ROOT)}: {m.group(0)}"
        for path in (REPO_ROOT / "mtg_collector").rglob("*.py")
        for m in replace.finditer(path.read_text())
        # A table named at run time could be any of them.
        if m.group(1).lower() in logged or "{" in m.group(1)
    ]
    assert found == []


def test_the_images_and_the_runner_build_the_same_materializer():
    flake = (REPO_ROOT / "flake.nix").read_text()
    pin = re.search(r'pname = "dumpster-kit-materializer";\s+version = "([^"]+)"', flake).group(1)
    for name in ("Containerfile.deps", "Containerfile.test"):
        text = (REPO_ROOT / name).read_text()
        assert re.findall(r"--tag v(\S+)", text) == [pin], name
        assert "COPY --from=materializer /out/bin/dumpster-kit-materializer" in text, name
