"""
Test ATTACH-based shared reference DB.

Exercises both the low-level attach_shared() function and the server's
_get_conn() path in default (single-DB) and shared-DB modes.

To run: uv run pytest tests/test_attach_shared.py -v
"""

import os
import sqlite3
import tempfile
from contextlib import closing
from unittest.mock import patch

import pytest

from mtg_collector.db.connection import attach_shared, open_connection
from mtg_collector.db.schema import SHARED_TABLES, SHARED_VIEWS, init_db
from mtg_collector.native_reply import tenant_opener
from mtg_collector.routes import (
    batches,
    binders,
    collection,
    deck_builder,
    decks,
    orders,
    sealed,
    settings,
    views,
    wishlist,
)
from tests.direct_call import answer, request

# ── Fixtures ──


@pytest.fixture
def shared_db_path():
    """Create a shared reference DB with schema and test data."""
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as f:
        path = f.name

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)

    conn.execute(
        "INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')"
    )
    conn.execute(
        "INSERT INTO cards (oracle_id, name, mana_cost, type_line, colors) "
        "VALUES ('oracle-1', 'Shared Card', '{R}', 'Creature', '[\"R\"]')"
    )
    conn.execute(
        "INSERT INTO cards (oracle_id, name, mana_cost, type_line, colors) "
        "VALUES ('oracle-2', 'Another Shared Card', '{G}', 'Instant', '[\"G\"]')"
    )
    conn.execute(
        "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity) "
        "VALUES ('print-1', 'oracle-1', 'tst', '1', 'R')"
    )
    conn.execute(
        "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity) "
        "VALUES ('print-2', 'oracle-2', 'tst', '2', 'U')"
    )
    # Populate latest_prices (materialized table)
    conn.execute(
        "INSERT INTO prices (set_code, collector_number, source, price_type, price, observed_at) "
        "VALUES ('tst', '1', 'tcgplayer', 'normal', 5.99, '2025-01-01T00:00:00')"
    )
    from mtg_collector.db.schema import refresh_latest_prices
    refresh_latest_prices(conn)
    conn.commit()
    conn.close()
    yield path
    os.unlink(path)


@pytest.fixture
def user_db_path():
    """Create an empty user DB with schema."""
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as f:
        path = f.name

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    conn.close()
    yield path
    os.unlink(path)


@pytest.fixture
def single_db_path():
    """Create a single DB with both reference and user data (default mode)."""
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as f:
        path = f.name

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)

    conn.execute(
        "INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')"
    )
    conn.execute(
        "INSERT INTO cards (oracle_id, name, mana_cost, type_line, colors) "
        "VALUES ('oracle-1', 'Local Card', '{R}', 'Creature', '[\"R\"]')"
    )
    conn.execute(
        "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity) "
        "VALUES ('print-1', 'oracle-1', 'tst', '1', 'R')"
    )
    conn.execute(
        "INSERT INTO collection (printing_id, status, finish, condition, acquired_at, source) "
        "VALUES ('print-1', 'owned', 'nonfoil', 'Near Mint', '2025-01-01T00:00:00', 'manual')"
    )
    conn.execute(
        "INSERT INTO prices (set_code, collector_number, source, price_type, price, observed_at) "
        "VALUES ('tst', '1', 'tcgplayer', 'normal', 3.50, '2025-01-01T00:00:00')"
    )
    from mtg_collector.db.schema import refresh_latest_prices
    refresh_latest_prices(conn)
    conn.commit()
    conn.close()
    yield path
    os.unlink(path)


# ── Low-level attach_shared() tests ──


def test_attach_creates_temp_views(user_db_path, shared_db_path):
    conn = sqlite3.connect(user_db_path, uri=True)
    attach_shared(conn, shared_db_path)

    temp_views = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_temp_master WHERE type='view'"
        ).fetchall()
    ]
    for table in SHARED_TABLES:
        assert table in temp_views, f"Missing temp view for {table}"
    for view in SHARED_VIEWS:
        assert view in temp_views, f"Missing temp view for {view}"
    conn.close()


def test_reads_resolve_to_shared_db(user_db_path, shared_db_path):
    conn = sqlite3.connect(user_db_path, uri=True)
    conn.row_factory = sqlite3.Row
    attach_shared(conn, shared_db_path)

    row = conn.execute("SELECT name FROM cards WHERE oracle_id = 'oracle-1'").fetchone()
    assert row is not None
    assert row["name"] == "Shared Card"

    # User DB's own cards table is empty
    assert conn.execute("SELECT COUNT(*) FROM main.cards").fetchone()[0] == 0
    conn.close()


def test_writes_go_to_user_db(user_db_path, shared_db_path):
    conn = sqlite3.connect(user_db_path, uri=True)
    conn.row_factory = sqlite3.Row
    attach_shared(conn, shared_db_path)

    conn.execute(
        "INSERT INTO collection (printing_id, status, finish, condition, acquired_at, source) "
        "VALUES ('print-1', 'owned', 'nonfoil', 'Near Mint', '2025-01-01T00:00:00', 'manual')"
    )
    conn.commit()

    assert conn.execute("SELECT COUNT(*) FROM main.collection").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM shared.collection").fetchone()[0] == 0
    conn.close()


def test_without_attach_works_normally(single_db_path):
    """Without ATTACH, everything works as a single DB."""
    conn = sqlite3.connect(single_db_path)
    conn.row_factory = sqlite3.Row

    row = conn.execute("SELECT name FROM cards WHERE oracle_id = 'oracle-1'").fetchone()
    assert row["name"] == "Local Card"
    assert conn.execute("SELECT COUNT(*) FROM collection").fetchone()[0] == 1
    conn.close()


# ── The routes' connection (tenant_opener) ──


def test_get_conn_default_mode(single_db_path):
    """_get_conn() without MTGC_SHARED_DB returns a plain connection."""
    get_conn = tenant_opener(single_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        conn = get_conn()
        row = conn.execute("SELECT name FROM cards WHERE oracle_id = 'oracle-1'").fetchone()
        assert row["name"] == "Local Card"
        assert conn.execute("SELECT COUNT(*) FROM collection").fetchone()[0] == 1
        conn.close()


def test_get_conn_shared_mode(user_db_path, shared_db_path):
    """_get_conn() with MTGC_SHARED_DB ATTACHes and creates temp views."""
    get_conn = tenant_opener(user_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", shared_db_path):
        conn = get_conn()

        # Reads reference data from shared DB
        row = conn.execute("SELECT name FROM cards WHERE oracle_id = 'oracle-1'").fetchone()
        assert row["name"] == "Shared Card"

        # User DB's cards table is empty (reads redirected via temp view)
        assert conn.execute("SELECT COUNT(*) FROM main.cards").fetchone()[0] == 0

        # Can write to user tables
        conn.execute(
            "INSERT INTO collection (printing_id, status, finish, condition, acquired_at, source) "
            "VALUES ('print-1', 'owned', 'nonfoil', 'Near Mint', '2025-01-01T00:00:00', 'manual')"
        )
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM main.collection").fetchone()[0] == 1
        conn.close()


def test_get_conn_shared_mode_nonexistent_path(single_db_path):
    """_get_conn() with MTGC_SHARED_DB pointing to a missing file falls back to default."""
    get_conn = tenant_opener(single_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", "/nonexistent/shared.sqlite"):
        conn = get_conn()
        row = conn.execute("SELECT name FROM cards WHERE oracle_id = 'oracle-1'").fetchone()
        assert row["name"] == "Local Card"
        conn.close()


# ── Repository layer through ATTACH ──


def test_collection_view_with_attach(user_db_path, shared_db_path):
    """collection_view joins cards + printings + sets — all from shared DB."""
    conn = sqlite3.connect(user_db_path, uri=True)
    conn.row_factory = sqlite3.Row
    attach_shared(conn, shared_db_path)

    # Add a collection entry via raw SQL (references shared printing)
    conn.execute(
        "INSERT INTO collection (printing_id, status, finish, condition, acquired_at, source) "
        "VALUES ('print-1', 'owned', 'nonfoil', 'Near Mint', '2025-01-01T00:00:00', 'manual')"
    )
    conn.commit()

    # collection_view denormalizes across shared + user data
    rows = conn.execute("SELECT * FROM collection_view").fetchall()
    assert len(rows) == 1
    row = dict(rows[0])
    assert row["name"] == "Shared Card"
    assert row["set_code"] == "tst"
    assert row["status"] == "owned"
    conn.close()


def test_collection_view_default_mode(single_db_path):
    """collection_view works normally in single-DB mode."""
    conn = sqlite3.connect(single_db_path)
    conn.row_factory = sqlite3.Row

    rows = conn.execute("SELECT * FROM collection_view").fetchall()
    assert len(rows) == 1
    assert rows[0]["name"] == "Local Card"
    conn.close()


def test_deck_with_attach(user_db_path, shared_db_path):
    """Decks work through ATTACH — deck cards reference shared printings."""
    from mtg_collector.db.models import Deck, DeckRepository

    conn = sqlite3.connect(user_db_path, uri=True)
    conn.row_factory = sqlite3.Row
    attach_shared(conn, shared_db_path)

    repo = DeckRepository(conn)
    deck_id = repo.add(Deck(id=None, name="Test Deck"))
    conn.commit()

    # Add collection entry and assign to deck
    conn.execute(
        "INSERT INTO collection (printing_id, status, finish, condition, acquired_at, source) "
        "VALUES ('print-1', 'owned', 'nonfoil', 'Near Mint', '2025-01-01T00:00:00', 'manual')"
    )
    conn.commit()
    col_id = conn.execute("SELECT id FROM collection WHERE printing_id = 'print-1'").fetchone()[0]
    repo.add_cards(deck_id, [col_id])
    conn.commit()

    cards = repo.get_cards(deck_id)
    assert len(cards) == 1
    assert cards[0]["name"] == "Shared Card"
    conn.close()


def test_card_search_with_attach(user_db_path, shared_db_path):
    """Card name search works through ATTACH."""
    conn = sqlite3.connect(user_db_path, uri=True)
    conn.row_factory = sqlite3.Row
    attach_shared(conn, shared_db_path)

    rows = conn.execute("SELECT * FROM cards WHERE name LIKE '%Shared%'").fetchall()
    assert len(rows) == 2

    row = conn.execute("SELECT * FROM cards WHERE name = 'Shared Card'").fetchone()
    assert row is not None
    assert row["oracle_id"] == "oracle-1"
    conn.close()


def test_multiple_connections_independent(user_db_path, shared_db_path):
    """Each connection gets its own ATTACH — no cross-contamination."""
    conn1 = sqlite3.connect(user_db_path, uri=True)
    conn1.row_factory = sqlite3.Row
    attach_shared(conn1, shared_db_path)

    conn2 = sqlite3.connect(user_db_path, uri=True)
    conn2.row_factory = sqlite3.Row
    # conn2 does NOT attach

    # conn1 sees shared data via temp views
    assert conn1.execute("SELECT COUNT(*) FROM cards").fetchone()[0] == 2
    # conn2 sees only local (empty) data
    assert conn2.execute("SELECT COUNT(*) FROM cards").fetchone()[0] == 0

    conn1.close()
    conn2.close()


# ── Price lookup with ATTACH ──


def _offer_nonfoil(db_path):
    """card_detail prices a printing by the finishes it offers."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("UPDATE printings SET finishes = '[\"nonfoil\"]'")
        conn.commit()


def test_card_detail_reads_prices_from_the_shared_db(user_db_path, shared_db_path):
    from mtg_collector.services.card_reads import card_detail

    _offer_nonfoil(shared_db_path)
    with closing(open_connection(user_db_path, shared_db_path, wal=False)) as conn:
        assert card_detail(conn, "print-1")["tcg_price"] == "5.99"


def test_card_detail_reads_prices_from_a_single_db(single_db_path):
    from mtg_collector.services.card_reads import card_detail

    _offer_nonfoil(single_db_path)
    with closing(open_connection(single_db_path, None, wal=False)) as conn:
        assert card_detail(conn, "print-1")["tcg_price"] == "3.5"


# ── busy_timeout prevents instant lock failures ──


def test_handler_write_error_does_not_lock_db(single_db_path):
    """Route writes must not lock the DB when an exception occurs.

    Reproduces the production bug: put_settings opens a connection and
    writes, but if an error occurs before conn.close(), the connection leaks
    and holds the write lock permanently, blocking all other writers.

    The fix is wrapping writes in try/finally so conn.close() always runs.
    """
    get_conn = tenant_opener(single_db_path)

    # A poison value that crashes during the str(value) call inside the write loop
    class Bomb:
        def __str__(self):
            raise RuntimeError("disk on fire")


    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        # It writes "good_key" then explodes on "bad_key"
        try:
            settings.put_settings(get_conn, {"good_key": "good_val", "bad_key": Bomb()})
        except RuntimeError:
            pass

        # The bug: without try/finally, the connection leaks with an open
        # write transaction, locking the DB for all subsequent writers.
        # With try/finally, conn.close() runs and the lock is released.
        conn2 = sqlite3.connect(single_db_path, timeout=1)
        conn2.execute("INSERT INTO settings (key, value) VALUES ('after_error', 'ok')")
        conn2.commit()
        conn2.close()

    check = sqlite3.connect(single_db_path)
    row = check.execute("SELECT value FROM settings WHERE key = 'after_error'").fetchone()
    assert row is not None
    assert row[0] == "ok"
    check.close()


def test_deck_add_cards_integrity_error_does_not_lock_db(single_db_path):
    """A non-ValueError exception must not leak the connection or its lock.

    Reproduces efj-mtgc-7rp: deck_add_cards caught only ValueError, so the
    IntegrityError raised by deck_cards' zone CHECK constraint escaped before
    conn.close(). The leaked connection held an open write transaction, and in
    WAL mode that wedges every subsequent writer with "database is locked".

    Also asserts the error still propagates — releasing the lock must not turn
    into swallowing the error.
    """
    setup = sqlite3.connect(single_db_path)
    setup.execute(
        "INSERT INTO decks (id, name, state_id, created_at, updated_at) "
        "VALUES (1, 'Test Deck', 1, '2025-01-01T00:00:00', '2025-01-01T00:00:00')"
    )
    setup.commit()
    setup.close()

    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        # The IntegrityError must reach the caller, not be converted into a
        # tidy JSON error response.
        with pytest.raises(sqlite3.IntegrityError):
            decks.deck_add_cards(get_conn, 
                1, {"collection_ids": [1], "zone": "not_a_real_zone"})

        # ...and the connection must have been released, so the next write
        # succeeds instead of failing with "database is locked".
        conn2 = sqlite3.connect(single_db_path, timeout=1)
        conn2.execute(
            "INSERT INTO settings (key, value) VALUES ('after_deck_error', 'ok')")
        conn2.commit()
        conn2.close()

    check = sqlite3.connect(single_db_path)
    row = check.execute(
        "SELECT value FROM settings WHERE key = 'after_deck_error'").fetchone()
    assert row is not None
    assert row[0] == "ok"
    check.close()


def test_binder_add_cards_integrity_error_does_not_lock_db(single_db_path):
    """Sibling of the deck handler — an IntegrityError the handler does not
    answer must propagate without leaking the connection.

    A non-existent binder no longer reaches the movement_log foreign key: the
    repository refuses it first as BinderNotFound, answered 404. So the
    IntegrityError is raised from the repository directly.
    """
    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        refused = binders.binder_add_cards(get_conn, 999999, {"collection_ids": [1]})
        assert (refused.status, refused.obj) == (404, {"error": "Binder not found"})

        with patch("mtg_collector.db.models.BinderRepository.add_cards",
                   side_effect=sqlite3.IntegrityError("FOREIGN KEY constraint failed")):
            with pytest.raises(sqlite3.IntegrityError):
                binders.binder_add_cards(get_conn, 1, {"collection_ids": [1]})

        conn2 = sqlite3.connect(single_db_path, timeout=1)
        conn2.execute(
            "INSERT INTO settings (key, value) VALUES ('after_binder_error', 'ok')")
        conn2.commit()
        conn2.close()

    check = sqlite3.connect(single_db_path)
    row = check.execute(
        "SELECT value FROM settings WHERE key = 'after_binder_error'").fetchone()
    assert row is not None
    assert row[0] == "ok"
    check.close()


def _abort_after(conn, event, table):
    """Install a trigger that aborts *after* a write has dirtied `table`.

    RAISE(ABORT) surfaces as sqlite3.IntegrityError. Because the row was
    already written, the connection is left holding an open write transaction
    — exactly the state a leaked connection wedges the DB in under WAL. A
    trigger (not a foreign key) is used deliberately: the deployed split-DB
    config runs with PRAGMA foreign_keys OFF, so FK errors are unreachable
    there, while trigger/CHECK aborts always fire.
    """
    conn.execute(
        f"CREATE TRIGGER boom_{event}_{table} AFTER {event} ON {table} "
        f"BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )


def _assert_writes_still_work(db_path, key):
    """The DB must still accept writes — i.e. the connection was released."""
    conn2 = sqlite3.connect(db_path, timeout=1)
    conn2.execute("INSERT INTO settings (key, value) VALUES (?, 'ok')", (key,))
    conn2.commit()
    conn2.close()

    check = sqlite3.connect(db_path)
    row = check.execute(
        "SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    assert row is not None
    assert row[0] == "ok"
    check.close()


def test_binder_create_error_does_not_lock_db(single_db_path):
    """binder_create must release its connection when the write fails."""
    setup = sqlite3.connect(single_db_path)
    _abort_after(setup, "INSERT", "binders")
    setup.commit()
    setup.close()

    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        # The error must reach the caller, not become a tidy JSON response.
        with pytest.raises(sqlite3.IntegrityError):
            binders.binder_create(get_conn, {"name": "Boom Binder"})

        _assert_writes_still_work(single_db_path, "after_binder_create_error")


def test_binder_update_error_does_not_lock_db(single_db_path):
    """binder_update must release its connection when the write fails."""
    setup = sqlite3.connect(single_db_path)
    setup.execute(
        "INSERT INTO binders (id, name, created_at, updated_at) "
        "VALUES (1, 'Binder', '2025-01-01T00:00:00', '2025-01-01T00:00:00')"
    )
    _abort_after(setup, "UPDATE", "binders")
    setup.commit()
    setup.close()

    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            binders.binder_update(get_conn, 1, {"name": "Renamed"})

        _assert_writes_still_work(single_db_path, "after_binder_update_error")


def test_binder_delete_error_does_not_lock_db(single_db_path):
    """binder_delete must release its connection when the write fails.

    The binder holds a card, so delete() writes movement_log rows and clears
    collection.binder_id before the DELETE aborts — the transaction is already
    dirty when the exception escapes.
    """
    setup = sqlite3.connect(single_db_path)
    setup.execute(
        "INSERT INTO binders (id, name, created_at, updated_at) "
        "VALUES (1, 'Binder', '2025-01-01T00:00:00', '2025-01-01T00:00:00')"
    )
    setup.execute("UPDATE collection SET binder_id = 1 WHERE id = 1")
    _abort_after(setup, "DELETE", "binders")
    setup.commit()
    setup.close()

    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            binders.binder_delete(get_conn, 1)

        _assert_writes_still_work(single_db_path, "after_binder_delete_error")


def test_view_create_error_does_not_lock_db(single_db_path):
    """view_create must release its connection when the write fails."""
    setup = sqlite3.connect(single_db_path)
    _abort_after(setup, "INSERT", "collection_views")
    setup.commit()
    setup.close()

    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            views.view_create(get_conn, 
                {"name": "Boom View", "filters_json": '{"q": "t:creature"}'})

        _assert_writes_still_work(single_db_path, "after_view_create_error")


def test_view_update_error_does_not_lock_db(single_db_path):
    """view_update must release its connection when the write fails."""
    setup = sqlite3.connect(single_db_path)
    setup.execute(
        "INSERT INTO collection_views (id, name, filters_json, created_at, updated_at) "
        "VALUES (1, 'View', '{}', '2025-01-01T00:00:00', '2025-01-01T00:00:00')"
    )
    _abort_after(setup, "UPDATE", "collection_views")
    setup.commit()
    setup.close()

    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            views.view_update(get_conn, 1, {"name": "Renamed"})

        _assert_writes_still_work(single_db_path, "after_view_update_error")


def test_view_delete_error_does_not_lock_db(single_db_path):
    """view_delete must release its connection when the write fails."""
    setup = sqlite3.connect(single_db_path)
    setup.execute(
        "INSERT INTO collection_views (id, name, filters_json, created_at, updated_at) "
        "VALUES (1, 'View', '{}', '2025-01-01T00:00:00', '2025-01-01T00:00:00')"
    )
    _abort_after(setup, "DELETE", "collection_views")
    setup.commit()
    setup.close()

    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            views.view_delete(get_conn, 1)

        _assert_writes_still_work(single_db_path, "after_view_delete_error")


def _seed_deck_fixtures(db_path):
    """Add a deck and a one-card batch to the standard single-DB fixture."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO decks (id, name, state_id, created_at, updated_at) "
        "VALUES (1, 'Test Deck', 1, '2025-01-01T00:00:00', '2025-01-01T00:00:00')"
    )
    conn.execute(
        "INSERT INTO batches (id, batch_uuid, name, batch_type, created_at) "
        "VALUES (1, 'batch-uuid-1', 'Test Batch', 'manual', '2025-01-01T00:00:00')"
    )
    conn.execute("UPDATE collection SET batch_id = 1")
    # set_expected_cards resolves finish from printings.finishes; give print-1 a finish
    # so the UNIQUE-violation tests still reach the integrity error they are testing.
    conn.execute("UPDATE printings SET finishes = ? WHERE printing_id = 'print-1'",
                 ('["nonfoil"]',))
    conn.commit()
    conn.close()


def _call_expecting_leak(fn, exc_type):
    """Run fn() expecting exc_type; assert it propagated and nothing leaked.

    Spies on sqlite3.connect so we can prove every connection the route
    opened was actually closed — that is the invariant try/finally restores,
    and it holds whether or not a write transaction was open at the time.
    """
    created = []
    real_connect = sqlite3.connect

    def spy(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        created.append(conn)
        return conn

    with patch.object(sqlite3, "connect", spy):
        with pytest.raises(exc_type):
            fn()

    assert created, "the route opened no connection — test trigger is wrong"
    for conn in created:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


def _assert_lock_released(db_path, key):
    """The WAL write lock must be free: an independent writer must succeed."""
    conn = sqlite3.connect(db_path, timeout=1)
    conn.execute("INSERT INTO settings (key, value) VALUES (?, 'ok')", (key,))
    conn.commit()
    conn.close()

    check = sqlite3.connect(db_path)
    row = check.execute(
        "SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    assert row is not None
    assert row[0] == "ok"
    check.close()


def test_deck_expected_set_error_does_not_lock_db(single_db_path):
    """set_expected_cards() DELETEs, then hits UNIQUE(deck_id, printing_id, zone).

    The DELETE opens the write transaction, so the leaked connection holds the
    WAL write lock.
    """
    _seed_deck_fixtures(single_db_path)
    get_conn = tenant_opener(single_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        _call_expecting_leak(
            lambda: decks.deck_expected_set(get_conn, 1, {"cards": [
                {"printing_id": "print-1", "zone": "mainboard"},
                {"printing_id": "print-1", "zone": "mainboard"},
            ]}),
            sqlite3.IntegrityError,
        )
        _assert_lock_released(single_db_path, "after_expected_set_error")


def test_deck_materialize_error_does_not_lock_db(single_db_path):
    """An expected card whose zone deck_cards' CHECK rejects.

    deck_expected_cards.zone has no CHECK, but materialize_deck() copies it
    into deck_cards.zone, which does. CHECK constraints fire regardless of
    PRAGMA foreign_keys, so this also reproduces in the split-DB deployment.
    """
    _seed_deck_fixtures(single_db_path)
    conn = sqlite3.connect(single_db_path)
    conn.execute(
        "INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity) "
        "VALUES (1, 'print-1', 'bogus_zone', 1)"
    )
    conn.commit()
    conn.close()

    get_conn = tenant_opener(single_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        _call_expecting_leak(
            lambda: decks.deck_materialize(get_conn, 1),
            sqlite3.IntegrityError,
        )
        _assert_lock_released(single_db_path, "after_materialize_error")


def test_batch_assign_deck_error_does_not_lock_db(single_db_path):
    """deck_cards' zone CHECK raises IntegrityError past the except ValueError.

    Same shape as the efj-mtgc-7rp reproduction: the handler caught only
    ValueError, so IntegrityError escaped before conn.close().
    """
    _seed_deck_fixtures(single_db_path)
    get_conn = tenant_opener(single_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        _call_expecting_leak(
            lambda: batches.batch_assign_deck(get_conn, 
                1, {"deck_id": 1, "deck_zone": "bogus_zone"}),
            sqlite3.IntegrityError,
        )
        _assert_lock_released(single_db_path, "after_batch_assign_error")


def test_deck_create_error_does_not_leak_conn(single_db_path):
    """int(origin_variation) raises after the connection is already open."""
    get_conn = tenant_opener(single_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        _call_expecting_leak(
            lambda: decks.deck_create(get_conn, 
                {"name": "X", "origin_variation": "abc"}),
            ValueError,
        )


def test_deck_update_error_does_not_leak_conn(single_db_path):
    """An unbindable parameter escapes DeckRepository.update()."""
    _seed_deck_fixtures(single_db_path)
    get_conn = tenant_opener(single_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        _call_expecting_leak(
            lambda: decks.deck_update(get_conn, 1, {"name": {"unbindable": 1}}),
            sqlite3.ProgrammingError,
        )


def test_deck_delete_error_does_not_leak_conn(single_db_path):
    """An unbindable deck_id escapes DeckRepository.delete()."""
    _seed_deck_fixtures(single_db_path)
    get_conn = tenant_opener(single_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        _call_expecting_leak(
            lambda: decks.deck_delete(get_conn, {"unbindable": 1}),
            sqlite3.ProgrammingError,
        )


def test_deck_reassemble_error_does_not_leak_conn(single_db_path):
    """An unbindable collection_id escapes DeckRepository.move_cards()."""
    _seed_deck_fixtures(single_db_path)
    get_conn = tenant_opener(single_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        _call_expecting_leak(
            lambda: decks.deck_reassemble(get_conn, 
                1, {"collection_ids": [{"unbindable": 1}]}),
            sqlite3.ProgrammingError,
        )


def test_builder_create_error_does_not_leak_conn(single_db_path):
    """An unbindable deck name escapes past the handler's except ValueError."""
    get_conn = tenant_opener(single_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        _call_expecting_leak(
            lambda: deck_builder.builder_create(get_conn, {
                "commander_oracle_id": "oracle-1",
                "state": "constructed",
                "name": {"unbindable": 1},
            }),
            sqlite3.ProgrammingError,
        )


def test_builder_remove_card_error_does_not_leak_conn(single_db_path):
    """An unbindable collection_id escapes DeckRepository.remove_cards()."""
    _seed_deck_fixtures(single_db_path)
    get_conn = tenant_opener(single_db_path)
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        _call_expecting_leak(
            lambda: deck_builder.builder_remove_card(get_conn, 
                1, {"collection_id": {"unbindable": 1}}),
            sqlite3.ProgrammingError,
        )


def _seed_sealed_product(db_path, *, entry_status=None, quantity=1):
    """Insert a sealed_products row, and optionally a sealed_collection entry."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO sealed_products (uuid, name, set_code, category, imported_at) "
        "VALUES ('sealed-uuid-1', 'Test Booster Box', 'tst', 'booster_box', "
        "'2025-01-01T00:00:00')"
    )
    if entry_status is not None:
        conn.execute(
            "INSERT INTO sealed_collection "
            "(id, sealed_product_uuid, quantity, condition, status, added_at) "
            "VALUES (1, 'sealed-uuid-1', ?, 'Near Mint', ?, '2025-01-01T00:00:00')",
            (quantity, entry_status),
        )
    conn.commit()
    conn.close()


def test_sealed_collection_add_integrity_error_does_not_lock_db(single_db_path):
    """sealed_collection_add must release the connection on any exception.

    Reproduces efj-mtgc-dw0: the handler closed the connection only on its
    success and not-found paths, so the IntegrityError raised by
    sealed_collection's status CHECK constraint escaped before conn.close().
    The leaked connection kept an open write transaction; under WAL mode that
    holds the write lock and every subsequent write fails "database is locked"
    until the service is restarted.

    Also asserts the error still propagates — releasing the lock must not turn
    into swallowing the error into a tidy JSON response.
    """
    _seed_sealed_product(single_db_path)
    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            sealed.collection_add(get_conn, {
                "sealed_product_uuid": "sealed-uuid-1",
                "status": "not_a_real_status",
            })

        _assert_writes_still_work(single_db_path, "after_sealed_add_error")


def test_sealed_collection_dispose_non_valueerror_does_not_lock_db(single_db_path):
    """sealed_collection_dispose catches only ValueError — anything else leaks.

    Disposing part of a stack takes the split path: the original entry is
    UPDATEd (opening a write transaction) and only then is the split row
    INSERTed. An unsupported JSON type for sale_price makes sqlite3 raise
    ProgrammingError on that INSERT, which sails past the narrow
    `except ValueError` and past conn.close() — leaving the write transaction,
    and the WAL write lock, held by the leaked connection.
    """
    _seed_sealed_product(single_db_path, entry_status="owned", quantity=3)
    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.ProgrammingError):
            sealed.collection_dispose(get_conn, 
                1, {"new_status": "sold", "quantity": 1,
                    "sale_price": {"usd": 5}})

        _assert_writes_still_work(single_db_path, "after_sealed_dispose_error")


def test_sealed_collection_bulk_dispose_error_does_not_lock_db(single_db_path):
    """sealed_collection_bulk_dispose has no except at all — every error leaks.

    The first id disposes cleanly (opening a write transaction); the second is
    an unsupported JSON type, so the lookup SELECT raises ProgrammingError with
    that transaction still open. Without a finally the connection — and the WAL
    write lock it holds — is never released.
    """
    _seed_sealed_product(single_db_path, entry_status="owned")
    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.ProgrammingError):
            sealed.collection_bulk_dispose(get_conn, 
                {"ids": [1, {"bad": "id"}], "new_status": "sold"})

        _assert_writes_still_work(single_db_path, "after_sealed_bulk_error")


_STATUS_LOG_BOMB = (
    "CREATE TRIGGER status_log_bomb AFTER INSERT ON status_log "
    "BEGIN SELECT RAISE(ABORT, 'status_log_bomb'); END"
)


def _arm_status_log_bomb(db_path):
    """Make any status_log insert abort, after the caller has dirtied a page."""
    conn = sqlite3.connect(db_path)
    conn.execute(_STATUS_LOG_BOMB)
    conn.commit()
    conn.close()


def _seed_order(db_path, *, ordered_card=False):
    """Insert order id 1, optionally with one 'ordered' collection row on it."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO orders (id, order_number, source, seller_name, order_date, created_at) "
        "VALUES (1, 'ORD-1', 'tcgplayer', 'Test Seller', '2025-01-01', "
        "'2025-01-01T00:00:00')"
    )
    cid = None
    if ordered_card:
        cur = conn.execute(
            "INSERT INTO collection "
            "(printing_id, status, finish, condition, acquired_at, source, order_id) "
            "VALUES ('print-1', 'ordered', 'nonfoil', 'Near Mint', "
            "'2025-01-01T00:00:00', 'order_import', 1)"
        )
        cid = cur.lastrowid
    conn.commit()
    conn.close()
    return cid


def test_order_add_card_error_does_not_lock_db(single_db_path):
    """order_add_card must release its connection when repo.add() fails.

    CollectionRepository.add() inserts the collection row (dirtying a page and
    taking the write lock) and then the status_log row, which the trigger
    aborts. Without try/finally the connection leaks with that write
    transaction still open and wedges every later writer.
    """
    _seed_order(single_db_path)
    _arm_status_log_bomb(single_db_path)

    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            orders.order_add_card(get_conn, 1, {"printing_id": "print-1"})

        _assert_writes_still_work(single_db_path, "after_order_add_card_error")


def test_order_commit_error_does_not_lock_db(single_db_path):
    """order_commit must release its connection when the commit fails.

    commit_orders() does real multi-row work — order row, collection rows,
    status_log rows — so an abort part-way through leaves an open write
    transaction. try/finally must not change those commit semantics, only
    guarantee the connection is closed.
    """
    _arm_status_log_bomb(single_db_path)

    get_conn = tenant_opener(single_db_path)
    payload = {
        "orders": [
            {
                "order_number": "ORD-COMMIT-1",
                "source": "tcgplayer",
                "seller_name": "Test Seller",
                "order_date": "2025-01-01",
                "total": 3.50,
                "items": [
                    {
                        "card_name": "Local Card",
                        "parsed_name": "Local Card",
                        "printing_id": "print-1",
                        "set_code": "tst",
                        "collector_number": "1",
                        "condition": "Near Mint",
                        "foil": False,
                        "quantity": 1,
                        "price": 3.50,
                    }
                ],
            }
        ]
    }

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            orders.order_commit(get_conn, payload)

        _assert_writes_still_work(single_db_path, "after_order_commit_error")


def test_collection_receive_error_does_not_lock_db(single_db_path):
    """collection_receive must release its connection when the flip fails.

    receive_card() updates the collection row to 'owned' and then writes the
    status_log row, which aborts — leaving the UPDATE's write lock held on a
    leaked connection.
    """
    cid = _seed_order(single_db_path, ordered_card=True)
    _arm_status_log_bomb(single_db_path)

    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            collection.collection_receive(get_conn, cid)

        _assert_writes_still_work(single_db_path, "after_collection_receive_error")


def test_order_receive_error_does_not_lock_db(single_db_path):
    """order_receive must release its connection when the batch flip fails.

    receive_order() updates every ordered card on the order and then logs each
    status change; the trigger aborts the log insert with the UPDATE already
    holding the write lock.
    """
    _seed_order(single_db_path, ordered_card=True)
    _arm_status_log_bomb(single_db_path)

    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            orders.order_receive(get_conn, 1, None)

        _assert_writes_still_work(single_db_path, "after_order_receive_error")


def test_order_receive_refuses_a_body_that_is_not_json(single_db_path):
    """One 400, and the order's cards are still ordered."""
    cid = _seed_order(single_db_path, ordered_card=True)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        answered = request(single_db_path, "POST", "/api/orders/1/receive", b"{")

    assert answered == (400, {"error": "Invalid JSON"})
    conn = sqlite3.connect(single_db_path)
    status = conn.execute("SELECT status FROM collection WHERE id = ?", (cid,)).fetchone()[0]
    conn.close()
    assert status == "ordered"


def _install_abort_trigger(db_path, name, event, table):
    """Add an AFTER-trigger on `table` that aborts the statement."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        f"CREATE TRIGGER {name} AFTER {event} ON {table} "
        f"BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    conn.commit()
    conn.close()


def _seed_wishlist_entry(db_path):
    """Insert an unfulfilled oracle-level wishlist row (id 1)."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO wishlist (id, oracle_id, priority, added_at, source) "
        "VALUES (1, 'oracle-1', 0, '2025-01-01T00:00:00', 'manual')"
    )
    conn.commit()
    conn.close()


def _assert_wal_write_lock_free(db_path, key):
    """An independent writer must succeed — the write lock was really released."""
    conn = sqlite3.connect(db_path, timeout=1)
    conn.execute("INSERT INTO settings (key, value) VALUES (?, 'ok')", (key,))
    conn.commit()
    conn.close()

    check = sqlite3.connect(db_path)
    row = check.execute(
        "SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    assert row is not None
    assert row[0] == "ok"
    check.close()


def test_wishlist_add_abort_does_not_lock_db(single_db_path):
    """wishlist_add has no except at all — every error leaks the connection.

    The INSERT into wishlist opens the write transaction and the AFTER-trigger
    aborts it, so the IntegrityError escapes past conn.close() with the WAL
    write lock still held by the leaked connection.
    """
    _install_abort_trigger(
        single_db_path, "wishlist_add_boom", "INSERT", "wishlist")
    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            wishlist.wishlist_add(get_conn, {"name": "Local Card"})

        _assert_wal_write_lock_free(single_db_path, "after_wishlist_add_error")


def test_wishlist_bulk_add_item_error_does_not_lock_db(single_db_path):
    """wishlist_bulk_add's per-item except does not cover the item unpack.

    `item.get("name")` runs *outside* the inner `except Exception`, so a
    non-dict entry raises AttributeError straight out of the handler. The
    preceding item has already been INSERTed, so the leaked connection holds an
    open write transaction and, with it, the WAL write lock.
    """
    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(AttributeError):
            wishlist.wishlist_bulk_add(get_conn, 
                {"cards": [{"name": "Local Card"}, "not-a-dict"]})

        _assert_wal_write_lock_free(single_db_path, "after_wishlist_bulk_error")


def test_wishlist_fulfill_abort_does_not_lock_db(single_db_path):
    """wishlist_fulfill has no except at all — every error leaks.

    The UPDATE opens the write transaction; the AFTER UPDATE trigger aborts the
    statement but leaves the transaction, and the WAL write lock, held.
    """
    _seed_wishlist_entry(single_db_path)
    _install_abort_trigger(
        single_db_path, "wishlist_fulfill_boom", "UPDATE", "wishlist")
    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            wishlist.wishlist_fulfill(get_conn, 1)

        _assert_wal_write_lock_free(
            single_db_path, "after_wishlist_fulfill_error")


def test_collection_add_abort_does_not_lock_db(single_db_path):
    """collection_add has no except at all — every error leaks.

    CollectionRepository.add() INSERTs the collection row and only then the
    status_log row. Aborting the status_log INSERT leaves the already-written
    collection row in an open write transaction, so the leaked connection pins
    the WAL write lock.
    """
    conn = sqlite3.connect(single_db_path)
    conn.execute("UPDATE printings SET finishes = '[\"nonfoil\"]' WHERE printing_id = 'print-1'")
    conn.commit()
    conn.close()
    _install_abort_trigger(
        single_db_path, "collection_add_boom", "INSERT", "status_log")
    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            collection.collection_add(get_conn, {"printing_id": "print-1"})

        _assert_wal_write_lock_free(single_db_path, "after_collection_add_error")


def test_collection_dispose_non_valueerror_does_not_lock_db(single_db_path):
    """collection_dispose catches only ValueError — anything else leaks.

    A valid owned -> sold transition UPDATEs the collection row and then logs
    the change to status_log. Aborting that INSERT raises IntegrityError, which
    sails past the narrow `except ValueError` and past conn.close() with the
    collection UPDATE — and the WAL write lock — still uncommitted.

    The `except ValueError` clause must stay exactly as narrow as it is: this
    test fails if it is widened into swallowing the IntegrityError.
    """
    _install_abort_trigger(
        single_db_path, "collection_dispose_boom", "INSERT", "status_log")
    get_conn = tenant_opener(single_db_path)

    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        with pytest.raises(sqlite3.IntegrityError):
            collection.collection_dispose(get_conn, 1, {"new_status": "sold"})

        _assert_wal_write_lock_free(
            single_db_path, "after_collection_dispose_error")


def test_collection_dispose_sets_a_lost_copy_back_to_owned(single_db_path):
    """The route shares repo.dispose: lost -> owned is accepted."""
    conn = sqlite3.connect(single_db_path)
    conn.execute("UPDATE collection SET status = 'lost' WHERE id = 1")
    conn.commit()
    conn.close()
    with patch("mtg_collector.cli.crack_pack_server._shared_db_path", None):
        answered = answer(single_db_path, collection.collection_dispose, 1, {"new_status": "owned"})
    assert answered == (200, {"ok": True})
