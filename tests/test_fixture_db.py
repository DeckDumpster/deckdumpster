"""The reused database copies must be indistinguishable from fresh ones (tests/fixture_db.py)."""

import os
import sqlite3
from contextlib import closing

import pytest

from tests.fixture_db import CopyPool, relax_durability


def _make_db(path, rows):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.executemany("INSERT INTO t VALUES (?)", [("x" * 500,)] * rows)
        conn.commit()
    return path


@pytest.fixture
def template(tmp_path):
    return _make_db(tmp_path / "template.sqlite", 600)


@pytest.fixture
def pool(tmp_path):
    return CopyPool(tmp_path / "spares")


@pytest.mark.parametrize("change", [
    "UPDATE t SET v = 'y' WHERE rowid = 300",
    "INSERT INTO t SELECT * FROM t",  # the file grows
    "DELETE FROM t",
])
def test_a_reused_copy_is_byte_identical_to_the_template(tmp_path, template, pool, change):
    first = pool.copy(template, tmp_path / "first.sqlite")
    inode = os.stat(first).st_ino
    with closing(sqlite3.connect(first)) as conn:
        conn.execute(change)
        conn.commit()
        if change.startswith("DELETE"):
            conn.execute("VACUUM")  # the file shrinks
    pool.release(first)

    second = pool.copy(template, tmp_path / "second.sqlite")

    assert os.stat(second).st_ino == inode, "the released copy was not reused"
    assert second.read_bytes() == template.read_bytes()
    assert not first.exists()


def test_uncheckpointed_wal_data_does_not_reach_the_next_copy(tmp_path, template, pool):
    first = pool.copy(template, tmp_path / "db.sqlite")
    conn = sqlite3.connect(first)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("DELETE FROM t")
    conn.commit()
    conn.close()
    pool.release(first)

    second = pool.copy(template, tmp_path / "db.sqlite")

    with closing(sqlite3.connect(second)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 600


def test_a_copy_still_held_open_is_not_reused(tmp_path, template, pool):
    first = pool.copy(template, tmp_path / "first.sqlite")
    leaked = sqlite3.connect(first)
    leaked.execute("SELECT COUNT(*) FROM t").fetchone()
    inode = os.stat(first).st_ino
    pool.release(first)

    second = pool.copy(template, tmp_path / "second.sqlite")

    assert os.stat(second).st_ino != inode
    leaked.close()


def test_relaxing_durability_leaves_a_wal_database_in_wal(tmp_path):
    with closing(sqlite3.connect(tmp_path / "wal.sqlite")) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        relax_durability(conn)
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 0


def test_relaxing_durability_keeps_a_rollback_journal_off_the_disk(tmp_path):
    with closing(sqlite3.connect(tmp_path / "plain.sqlite")) as conn:
        relax_durability(conn)
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "memory"
