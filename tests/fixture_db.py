"""Writable copies of large test databases that cost few disk writes.

The checked-in fixture is ~60 MB and several schema versions old. Copying and
migrating it per test wrote over 200 MB each time. Instead it is migrated once
per run (shared by the xdist workers), and a copy a finished test hands back is
reused by the next one: only the blocks that differ from the template are
rewritten, so the next test still starts from a byte-identical file.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "test-data.sqlite"
_BLOCK = 64 * 1024
_SIDECARS = ("-wal", "-shm", "-journal")
_FD_DIR = Path("/proc/self/fd")


def relax_durability(conn: sqlite3.Connection) -> None:
    """For a database the test throws away: no fsync, rollback journal in memory.

    A WAL database stays WAL -- leaving it would change the behaviour under test.
    """
    conn.execute("PRAGMA synchronous = OFF")
    if not conn.in_transaction and conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete":
        conn.execute("PRAGMA journal_mode = MEMORY")


def migrated_fixture(shared_dir: Path) -> Path:
    """The fixture at the current schema, built by whichever process asks first.

    Callers must treat the file as read-only; take a copy to write to it.
    """
    from mtg_collector.db.schema import init_db

    target = shared_dir / "migrated-fixture.sqlite"
    with open(shared_dir / "migrated-fixture.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not target.exists():
            building = target.with_suffix(".building")
            shutil.copyfile(FIXTURE, building)
            with closing(sqlite3.connect(building)) as conn:
                relax_durability(conn)
                init_db(conn)
            os.rename(building, target)
    return target


def _is_open(path: Path) -> bool:
    """Whether this process may still hold the file, e.g. through a leaked connection.

    Only Linux can say; elsewhere every file counts as held, so none is reused.
    """
    if not _FD_DIR.is_dir():
        return True
    want = path.stat()
    for fd in os.listdir(_FD_DIR):
        try:
            got = os.stat(_FD_DIR / fd)
        except OSError:  # closed since the listing (the listing's own fd)
            continue
        if (got.st_dev, got.st_ino) == (want.st_dev, want.st_ino):
            return True
    return False


def _restore(path: Path, template: Path) -> None:
    """Make ``path`` byte-identical to ``template``, writing only what differs."""
    with open(template, "rb") as src, open(path, "r+b", buffering=0) as dst:
        offset = 0
        while block := src.read(_BLOCK):
            if os.pread(dst.fileno(), len(block), offset) != block:
                os.pwrite(dst.fileno(), block, offset)
            offset += len(block)
        dst.truncate(offset)


class CopyPool:
    """Copies of template databases; a released copy is reused for the same template."""

    def __init__(self, spare_dir: Path):
        self._dir = spare_dir
        self._dir.mkdir(parents=True, exist_ok=True)
        self._spares: dict[Path, list[Path]] = {}
        self._out: dict[Path, Path] = {}
        self._count = 0

    def copy(self, template: Path, dest: Path) -> Path:
        """Put a pristine writable copy of ``template`` at ``dest``.

        ``template`` must not change while the pool is in use.
        """
        spares = self._spares.get(template, [])
        while spares:
            spare = spares.pop()
            # A connection nobody closed could still write into a reused file.
            if _is_open(spare):
                spare.unlink()
                continue
            _restore(spare, template)
            os.replace(spare, dest)
            break
        else:
            shutil.copyfile(template, dest)
        self._out[dest] = template
        return dest

    def release(self, dest: Path) -> None:
        """Take back a copy whose test is done with it. ``dest`` stops existing."""
        template = self._out.pop(dest)
        for suffix in _SIDECARS:
            Path(f"{dest}{suffix}").unlink(missing_ok=True)
        if dest.exists():
            self._count += 1
            spare = self._dir / f"spare-{self._count}.sqlite"
            os.replace(dest, spare)
            self._spares.setdefault(template, []).append(spare)

    def close(self) -> None:
        shutil.rmtree(self._dir, ignore_errors=True)
