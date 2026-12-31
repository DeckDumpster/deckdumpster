"""Each person's file of friends' cards: the site's side of the materializer.

The program (dumpster-kit-materializer, declared by `friends_cards.toml`) writes
the copies in `$MTGC_HOME/friends/`. This module says which accounts are on, has
the program add or remove their change log, confirms that a closed account's
cards are gone, and judges the program's health and its copies.

There is a copy where sharing is on, one active account allows another and both
are active. An account is on, its changes logged, while there is a copy of its
cards. The list of those is also kept in `sharing.sqlite` (`copied`), where the
program reads it. While the program runs, a change to who allows whom is followed
at once (`_follow`).
"""

from __future__ import annotations

import contextlib
import json
import os
import selectors
import signal
import sqlite3
import subprocess
import time
import tomllib
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from mtg_collector.access import multitenant_enabled, sharing_enabled
from mtg_collector.db import file_writes
from mtg_collector.tenancy import paths

PROGRAM = "dumpster-kit-materializer"
DECLARATION = Path(__file__).resolve().parent.parent / "friends_cards.toml"
LOG_TABLE = "materializer_log"
#: A change waiting longer than this raises the alarm.
ALARM_AFTER_S = 60
#: How long closing or deleting an account waits for the program.
GONE_TIMEOUT_S = 15.0
#: How long the nightly check gives a copy that differs to catch up.
SETTLE_TIMEOUT_S = 30.0


class FriendsCopyError(RuntimeError):
    pass


def declaration() -> dict:
    return tomllib.loads(DECLARATION.read_text())


def logged_tables() -> set[str]:
    """The tables of a person's file that the change log is on."""
    return {t["name"] for view in declaration()["view"] for t in view["table"]}


def copies_dir() -> Path:
    return paths.home() / declaration()["view"][0]["copies"]


def _installed_declaration() -> Path:
    """The declaration beside the files it names, rewritten when a release changes it."""
    target = paths.home() / DECLARATION.name
    text = DECLARATION.read_text()
    if not target.exists() or target.read_text() != text:
        partial = target.with_name(f".{target.name}.{os.getpid()}")
        partial.write_text(text)
        partial.replace(target)
    return target


def _program(command: str, *args: str) -> None:
    try:
        result = subprocess.run(
            [PROGRAM, command, str(_installed_declaration()), *args],
            capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FriendsCopyError(f"{PROGRAM} {command} failed: {exc}") from exc
    if result.returncode != 0:
        raise FriendsCopyError(f"{PROGRAM} {command} failed: {result.stderr.strip()}")


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode=ro", uri=True, timeout=10.0)


def _has_log(path: Path) -> bool:
    with contextlib.closing(_read_only(path)) as conn:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (LOG_TABLE,)).fetchone() is not None


def _registry_states() -> dict[str, str]:
    from mtg_collector.db import registry

    with contextlib.closing(registry.open_registry(create=False)) as accounts:
        return {r["database_id"]: registry.state(r) for r in registry.list_tenants(accounts)}


def _pairs() -> set[tuple[str, str]]:
    """(viewer, owner) for every copy there should be, from the permissions themselves."""
    if not sharing_enabled() or not paths.sharing_file().exists():
        return set()
    from mtg_collector.db import sharing

    # Not read-only: whoever is making the file may not have made the table yet.
    with contextlib.closing(sharing.open_sharing()) as rows:
        allowed = sharing.allowed(rows)
    # A new site has no registry until its first account, and nobody allowed.
    states = _registry_states() if allowed else {}
    return {(viewer, owner) for viewer, owner in allowed
            if states.get(viewer) == states.get(owner) == "active"}


def accounts_on() -> set[str]:
    """The accounts whose cards may be copied now."""
    return {owner for _, owner in _pairs()}


def sync() -> list[str]:
    """Make every file match who allows whom: the log and triggers in each account
    that is on, and in no other, and the program's list of them. Returns what
    failed, one line each; one account's failure does not stop the others."""
    if not multitenant_enabled():
        return []
    from mtg_collector.db import sharing

    on = accounts_on()
    listed = set()
    if paths.sharing_file().exists():
        with contextlib.closing(sharing.open_sharing()) as rows:
            listed = sharing.copied(rows)
    failed = {}

    def each(command: str, file: Path, wanted: bool) -> None:
        try:
            database_id = paths.validate_database_id(file.stem)
            if (database_id in on) == wanted and (wanted or _has_log(file)):
                _program(command, database_id)
        except (FriendsCopyError, paths.InvalidDatabaseId, sqlite3.Error) as exc:
            failed[file.stem] = f"{file.stem}: {exc}"

    folder = paths.tenants_dir()
    files = sorted(folder.glob("*.sqlite")) if folder.is_dir() else []
    # A log before its account is listed, so nothing is copied that is not logged;
    for file in files:
        each("add", file, True)
    # and unlisted before its log goes, so the program deletes their cards.
    if listed or on:
        with contextlib.closing(sharing.open_sharing()) as rows:
            sharing.set_copied(rows, on - (failed.keys() - listed))
    for file in files:
        each("remove", file, False)
    return list(failed.values())


def restore_log(conn: sqlite3.Connection) -> None:
    """The last step of a migration: a rebuilt table has lost its triggers."""
    if not sharing_enabled():
        return
    main = next(row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main")
    file = Path(main)
    if not main or file.parent.resolve() != paths.tenants_dir().resolve():
        return
    if file.stem in accounts_on():
        _program("add", file.stem)


# -- an account that closes ---------------------------------------------------


def _holding(database_id: str) -> list[str]:
    """The copy files that still hold anything of an account, or belong to it."""
    folder = copies_dir()
    if not folder.is_dir():
        return []
    found = [p.name for p in folder.glob(f"{database_id}.sqlite*")]
    for file in folder.glob("*.sqlite"):
        if file.stem == database_id:
            continue
        try:
            with contextlib.closing(_read_only(file)) as copy:
                tables = [r[0] for r in copy.execute(
                    "SELECT m.name FROM sqlite_master m WHERE m.type = 'table' AND EXISTS "
                    "(SELECT 1 FROM pragma_table_info(m.name) WHERE name = 'owner')")]
                if any(copy.execute(f'SELECT 1 FROM "{t}" WHERE owner = ?', (database_id,))
                       .fetchone() for t in tables):
                    found.append(file.name)
        except sqlite3.Error:
            if file.exists():
                found.append(file.name)  # unread is unchecked
    return found


def close_account(database_id: str) -> None:
    """Take a closed account's cards out of every friend's file, drop its own,
    and its log. Raises while any of that is not checked done."""
    deadline = time.monotonic() + GONE_TIMEOUT_S
    while (left := _holding(database_id)) and time.monotonic() < deadline:
        time.sleep(0.2)
    if left:
        raise FriendsCopyError(
            f"{database_id} is not done: its cards, or its own file of friends' cards, are still "
            f"in {', '.join(sorted(left))} under {copies_dir()}. Start the materializer "
            "(systemctl --user start mtgc-materializer-<instance>) and run the same command again.")
    file = paths.tenant_db_file(database_id)
    if file.exists() and _has_log(file):
        _program("remove", database_id)


# -- the program --------------------------------------------------------------


def _look(rows: sqlite3.Connection) -> tuple[set[str], set[str]]:
    """(who is on, who the program's list has), with every write heard of so far.

    A commit writes the -wal, which wakes us, before readers can see it. Taking
    the write lock waits for that commit to finish."""
    from mtg_collector.db import registry, sharing

    with sharing.writing(rows):
        allowed = sharing.allowed(rows)
    # The registry decides nothing until somebody is allowed, and may not be there.
    if allowed:
        with contextlib.closing(registry.open_registry(create=False)) as accounts:
            accounts.execute("BEGIN IMMEDIATE")
            accounts.execute("COMMIT")
    return accounts_on(), sharing.copied(rows)


def _follow(child: subprocess.Popen) -> int:
    """Sync whenever who is on changes, so that an Allow or a switch needs neither
    the next check nor a restart. Sleeps until sharing.sqlite or the registry is
    written or the program ends. Returns the program's exit code."""
    from mtg_collector.db import sharing

    files = (paths.sharing_file(), paths.registry_file())
    with contextlib.closing(sharing.open_sharing()) as rows, \
            contextlib.closing(file_writes.Writes(
                paths.home(), {f.name + end for f in files for end in ("", "-wal")})) as writes, \
            selectors.DefaultSelector() as waiting, \
            open(os.pidfd_open(child.pid), "rb", buffering=0) as ended:
        waiting.register(writes, selectors.EVENT_READ)
        waiting.register(ended, selectors.EVENT_READ)
        # What a sync that failed left: not tried again until it differs.
        failed = None
        while True:
            # Watched before looking, so a write made while syncing is looked at again.
            on, listed = _look(rows)
            if on == listed:
                failed = None
            elif (on, listed) != failed:
                lines = sync()
                for line in lines:
                    print(f"friends-copy: {line}", flush=True)
                failed = (on, sharing.copied(rows)) if lines else None
            while True:
                ready = {key.fileobj for key, _ in waiting.select()}
                if ended in ready:
                    return child.wait()
                if writes.seen():
                    break


def run() -> None:
    """Run the program until this process is told to stop."""
    if not multitenant_enabled():
        print("single-tenant: no friends' cards to keep")
        return
    for line in sync():
        print(f"friends-copy: {line}", flush=True)
    paths.ensure_private_dir(paths.tenants_dir())
    paths.ensure_private_dir(copies_dir())
    # A child, not exec: this is the container's first process, and the kernel
    # drops a SIGTERM the first process has no handler for.
    child = subprocess.Popen([PROGRAM, "run", str(_installed_declaration())])
    stopped = []

    def stop(*_):
        stopped.append(True)
        child.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        code = _follow(child) if sharing_enabled() else child.wait()
    finally:
        child.kill()  # nothing to a child that has ended
    if not stopped:
        raise FriendsCopyError(f"{PROGRAM} ended by itself (exit {code})")


# -- the alarm ----------------------------------------------------------------


def judge(oldest_waiting: list[float]) -> str | None:
    """What is wrong, from the oldest waiting ages the program reported lately."""
    if not oldest_waiting:
        return "the materializer has been silent"
    if max(oldest_waiting) > ALARM_AFTER_S:
        return f"a change has waited {max(oldest_waiting):.0f} s to reach a friend's file"
    return None


def check(reply: str) -> list[str]:
    """What should raise the alarm now, given the metrics store's reply to
    deploy/materializer-check.sh's query. Also puts back a missing log."""
    if not multitenant_enabled():
        return []
    problems = sync()
    if accounts_on():
        readings = [float(series["value"][1]) for series in json.loads(reply)["data"]["result"]]
        if wrong := judge(readings):
            problems.append(wrong)
    return problems


# -- the nightly comparison ---------------------------------------------------


@dataclass
class Compared:
    viewer: str
    owner: str
    missing: int = 0
    extra: int = 0
    different: int = 0
    no_copy: bool = False
    #: A copy still holds an owner it may not, rows or none.
    not_allowed: bool = False

    @property
    def ok(self) -> bool:
        return not (self.missing or self.extra or self.different or self.no_copy
                    or self.not_allowed)

    def __str__(self) -> str:
        counts = f"missing={self.missing} extra={self.extra} different={self.different}"
        state = "ok" if self.ok else "DIFFERS"
        return f"{state} copy={self.viewer} owner={self.owner} {counts}" + (
            " no-copy" if self.no_copy else "") + (" not-allowed" if self.not_allowed else "")


def _source_rows(conn, table: dict) -> dict:
    values = table.get("values", {})
    columns = ", ".join([f'r."{table["key"]}"', *(f"({values[c]})" for c in sorted(values))])
    sql = f'SELECT {columns} FROM "{table["name"]}" AS r WHERE ({table.get("where", "1")})'
    return {row[0]: tuple(row[1:]) for row in conn.execute(sql)}


def _copy_rows(conn, table: dict, owner: str) -> dict:
    columns = ", ".join([f'"{table["key"]}"', *(f'"{c}"' for c in sorted(table.get("values", {})))])
    sql = f'SELECT {columns} FROM "{table["name"]}" WHERE owner = ?'
    return {row[0]: tuple(row[1:]) for row in conn.execute(sql, (owner,))}


def _laid_out(copy: sqlite3.Connection) -> bool:
    """The program creates a copy's file first and its tables, all at once, after."""
    return copy.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'materializer_progress'").fetchone() is not None


def _held_pairs() -> set[tuple[str, str]]:
    folder = copies_dir()
    pairs = set()
    for file in folder.glob("*.sqlite") if folder.is_dir() else []:
        with contextlib.closing(_read_only(file)) as copy:
            if _laid_out(copy):
                pairs |= {(file.stem, r[0]) for r in copy.execute(
                    "SELECT owner FROM materializer_progress")}
    return pairs


def _compare_one(viewer: str, owner: str, expected: bool) -> Compared:
    result = Compared(viewer, owner, not_allowed=not expected)
    tables = declaration()["view"][0]["table"]
    file = copies_dir() / f"{viewer}.sqlite"
    with contextlib.closing(_read_only(paths.tenant_db_file(owner))) if expected else \
            contextlib.nullcontext() as source:
        with contextlib.closing(_read_only(file)) if file.exists() else \
                contextlib.nullcontext() as copy:
            laid_out = copy is not None and _laid_out(copy)
            if expected:
                result.no_copy = not laid_out or not copy.execute(
                    "SELECT 1 FROM materializer_progress WHERE owner = ?", (owner,)).fetchone()
            for table in tables:
                want = _source_rows(source, table) if expected else {}
                have = _copy_rows(copy, table, owner) if laid_out else {}
                result.missing += len(want.keys() - have.keys())
                result.extra += len(have.keys() - want.keys())
                result.different += sum(want[k] != have[k] for k in want.keys() & have.keys())
    return result


def compare_copies() -> list[Compared]:
    """Every copy against its source: counts only, never what a card is."""
    deadline = time.monotonic() + SETTLE_TIMEOUT_S
    while True:
        expected = _pairs()
        results = [_compare_one(viewer, owner, (viewer, owner) in expected)
                   for viewer, owner in sorted(expected | _held_pairs())]
        if all(r.ok for r in results) or time.monotonic() >= deadline:
            return results
        time.sleep(1.0)
