"""The reused database copies must be indistinguishable from fresh ones (tests/fixture_db.py)."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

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
    # Closing checkpoints and removes the log, so put it back as a killed writer would leave it.
    wal = tmp_path / "db.sqlite-wal"
    log = wal.read_bytes()
    conn.close()
    wal.write_bytes(log)
    pool.release(first)

    assert not wal.exists()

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


# The two rules the shared conftest adds around each test, seen from a run of their own.
_INNER = """
import os
from pathlib import Path

from mtg_collector.db.connection import get_connection

OUT = Path(os.environ["INNER_OUT"])
handles = []


def test_1_passes(copy_db):
    copy_db(OUT / "template.sqlite", OUT / "passed.sqlite")
    handles.append(get_connection(str(OUT / "cached.sqlite")))


def test_2_gets_its_own_connection_to_a_reused_path():
    assert get_connection(str(OUT / "cached.sqlite")) is not handles[0]


def test_3_fails(copy_db):
    copy_db(OUT / "template.sqlite", OUT / "failed.sqlite")
    assert False
"""


def test_only_a_failed_test_keeps_its_copy_and_no_cached_connection_outlives_a_test(tmp_path):
    repo = Path(__file__).resolve().parent.parent
    _make_db(tmp_path / "template.sqlite", 1)
    (tmp_path / "test_inner.py").write_text(_INNER)
    env = {**os.environ, "PYTHONPATH": str(repo), "INNER_OUT": str(tmp_path),
           "PYTEST_PROGRESS_FILE": str(tmp_path / "progress.jsonl")}
    env.pop("PYTEST_XDIST_WORKER", None)

    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-c", os.devnull, "--rootdir", str(tmp_path),
         "--basetemp", str(tmp_path / "basetemp"), "-p", "tests.conftest", "-p", "no:cacheprovider",
         str(tmp_path / "test_inner.py")],
        capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120)

    assert "1 failed, 2 passed" in run.stdout, run.stdout + run.stderr
    assert not (tmp_path / "passed.sqlite").exists()
    assert (tmp_path / "failed.sqlite").exists()
