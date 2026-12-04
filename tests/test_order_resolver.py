"""
Tests for order resolution and commit (local lookups only).

To run: pytest tests/test_order_resolver.py -v
"""

import os
import tempfile

import pytest

from mtg_collector.db import (
    get_connection,
    init_db,
    CardRepository,
    SetRepository,
    PrintingRepository,
    CollectionRepository,
    OrderRepository,
)
from mtg_collector.db.connection import close_connection
from mtg_collector.db.models import CollectionEntry, Order
from mtg_collector.services.order_parser import ParsedOrder, ParsedOrderItem
from mtg_collector.services.order_resolver import (
    resolve_orders,
    commit_orders,
    ResolvedOrder,
    ResolvedItem,
)

# Minimal test card data inserted directly into the DB
_TEST_CARD = {
    "oracle_id": "test-oracle-001",
    "name": "Test Card Alpha",
}
_TEST_SET = {
    "set_code": "tst",
    "set_name": "Test Set",
}
_TEST_PRINTING = {
    "printing_id": "test-printing-001",
    "oracle_id": "test-oracle-001",
    "set_code": "tst",
    "collector_number": "1",
    "rarity": "common",
}


def _seed_test_data(conn):
    """Insert minimal card/set/printing rows for tests that need a real printing_id."""
    conn.execute(
        "INSERT OR IGNORE INTO cards (oracle_id, name) VALUES (?, ?)",
        (_TEST_CARD["oracle_id"], _TEST_CARD["name"]),
    )
    conn.execute(
        "INSERT OR IGNORE INTO sets (set_code, set_name) VALUES (?, ?)",
        (_TEST_SET["set_code"], _TEST_SET["set_name"]),
    )
    conn.execute(
        "INSERT OR IGNORE INTO printings (printing_id, oracle_id, set_code, collector_number, rarity) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            _TEST_PRINTING["printing_id"],
            _TEST_PRINTING["oracle_id"],
            _TEST_PRINTING["set_code"],
            _TEST_PRINTING["collector_number"],
            _TEST_PRINTING["rarity"],
        ),
    )
    conn.commit()


@pytest.fixture
def test_db():
    """Create a temporary database with test card data."""
    close_connection()
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as f:
        db_path = f.name

    conn = get_connection(db_path)
    init_db(conn)
    _seed_test_data(conn)

    yield db_path, conn

    close_connection()
    os.unlink(db_path)


@pytest.fixture
def repos(test_db):
    db_path, conn = test_db
    return {
        "conn": conn,
        "card_repo": CardRepository(conn),
        "set_repo": SetRepository(conn),
        "printing_repo": PrintingRepository(conn),
        "collection_repo": CollectionRepository(conn),
        "order_repo": OrderRepository(conn),
    }


class TestOrderRepository:
    def test_add_and_get(self, repos):
        order_repo = repos["order_repo"]
        conn = repos["conn"]

        order = Order(
            id=None,
            order_number="TEST-123",
            source="tcgplayer",
            seller_name="Test Seller",
            order_date="January 1, 2026",
            total=10.00,
        )
        oid = order_repo.add(order)
        conn.commit()

        fetched = order_repo.get(oid)
        assert fetched is not None
        assert fetched.order_number == "TEST-123"
        assert fetched.seller_name == "Test Seller"
        assert fetched.total == 10.00

    def test_get_by_number(self, repos):
        order_repo = repos["order_repo"]
        conn = repos["conn"]

        for seller in ["Seller A", "Seller B"]:
            order_repo.add(Order(
                id=None,
                order_number="SHARED-NUM",
                source="tcgplayer",
                seller_name=seller,
            ))
        conn.commit()

        orders = order_repo.get_by_number("SHARED-NUM")
        assert len(orders) == 2

    def test_list_all_with_card_count(self, repos):
        order_repo = repos["order_repo"]
        collection_repo = repos["collection_repo"]
        conn = repos["conn"]

        oid = order_repo.add(Order(id=None, order_number="CNT-1", source="tcgplayer"))

        collection_repo.add(CollectionEntry(
            id=None, printing_id=_TEST_PRINTING["printing_id"], finish="nonfoil",
            status="ordered", order_id=oid,
        ))
        conn.commit()

        orders = order_repo.list_all()
        assert len(orders) >= 1
        found = [o for o in orders if o["order_number"] == "CNT-1"]
        assert found[0]["card_count"] == 1

    def test_receive_order(self, repos):
        order_repo = repos["order_repo"]
        collection_repo = repos["collection_repo"]
        conn = repos["conn"]

        oid = order_repo.add(Order(id=None, order_number="RCV-1", source="tcgplayer"))

        cid = collection_repo.add(CollectionEntry(
            id=None, printing_id=_TEST_PRINTING["printing_id"], finish="nonfoil",
            status="ordered", order_id=oid,
        ))
        conn.commit()

        count = order_repo.receive_order(oid)
        conn.commit()
        assert count == 1

        entry = collection_repo.get(cid)
        assert entry.status == "owned"


class TestCommitOrders:
    def test_commit_creates_order_and_cards(self, repos):
        order_repo = repos["order_repo"]
        collection_repo = repos["collection_repo"]
        conn = repos["conn"]

        sid = _TEST_PRINTING["printing_id"]

        parsed = ParsedOrder(
            order_number="COMMIT-1",
            source="tcgplayer",
            seller_name="Test Seller",
            total=5.00,
        )
        item = ParsedOrderItem(
            card_name="Test Card",
            condition="Near Mint",
            quantity=1,
            price=5.00,
        )
        resolved_item = ResolvedItem(
            parsed=item,
            printing_id=sid,
            card_name="Test Card",
        )
        resolved_order = ResolvedOrder(parsed=parsed, items=[resolved_item])

        summary = commit_orders(
            [resolved_order], order_repo, collection_repo, conn,
            status="ordered", source="order_import",
        )

        assert summary["orders_created"] == 1
        assert summary["cards_added"] == 1

    def test_commit_never_absorbs_existing_owned_copies(self, repos):
        """Regression: importing an order must NOT reassign pre-existing copies.

        A copy you already own (from Moxfield import, corner ingest, an earlier
        order, …) is a different physical card from a copy in a new order.
        Importing an order with the same printing must create new rows and leave
        the existing copies' order_id untouched — not silently absorb them.
        """
        order_repo = repos["order_repo"]
        collection_repo = repos["collection_repo"]
        conn = repos["conn"]

        sid = _TEST_PRINTING["printing_id"]

        # Two copies already owned via unrelated channels, no order attached.
        existing_ids = [
            collection_repo.add(CollectionEntry(
                id=None, printing_id=sid, finish="nonfoil",
                status="owned", order_id=None, source="moxfield_import",
            )),
            collection_repo.add(CollectionEntry(
                id=None, printing_id=sid, finish="nonfoil",
                status="owned", order_id=None, source="corner_ingest",
            )),
        ]
        conn.commit()

        # Import an order of 3 of the same printing, also as owned.
        parsed = ParsedOrder(order_number="LINK-1", source="cardkingdom", seller_name="Card Kingdom")
        item = ParsedOrderItem(card_name="Card", condition="Near Mint", quantity=3)
        resolved_item = ResolvedItem(parsed=item, printing_id=sid, card_name="Card")
        resolved_order = ResolvedOrder(parsed=parsed, items=[resolved_item])

        summary = commit_orders(
            [resolved_order], order_repo, collection_repo, conn,
            status="owned", source="order_import",
        )

        # All 3 ordered copies are brand-new rows.
        assert summary["cards_added"] == 3
        # The pre-existing owned copies are untouched — still no order attached.
        for cid in existing_ids:
            row = conn.execute(
                "SELECT order_id, source FROM collection WHERE id = ?", (cid,)
            ).fetchone()
            assert row["order_id"] is None
            assert row["source"] in ("moxfield_import", "corner_ingest")
        # Net: 2 pre-existing + 3 ordered = 5 total copies of this printing.
        total = conn.execute(
            "SELECT COUNT(*) FROM collection WHERE printing_id = ?", (sid,)
        ).fetchone()[0]
        assert total == 5

    def test_commit_skips_unresolved(self, repos):
        order_repo = repos["order_repo"]
        collection_repo = repos["collection_repo"]
        conn = repos["conn"]

        parsed = ParsedOrder(order_number="SKIP-1", source="tcgplayer")
        item = ParsedOrderItem(card_name="Nonexistent Card", condition="Near Mint")
        resolved_item = ResolvedItem(
            parsed=item,
            printing_id=None,
            error="Card not found",
        )
        resolved_order = ResolvedOrder(parsed=parsed, items=[resolved_item])

        summary = commit_orders(
            [resolved_order], order_repo, collection_repo, conn,
        )

        assert summary["cards_added"] == 0
        assert len(summary["errors"]) == 1


class TestCollectionEntryOrderId:
    def test_add_with_order_id(self, repos):
        order_repo = repos["order_repo"]
        collection_repo = repos["collection_repo"]
        conn = repos["conn"]

        oid = order_repo.add(Order(id=None, order_number="OID-1", source="tcgplayer"))

        cid = collection_repo.add(CollectionEntry(
            id=None, printing_id=_TEST_PRINTING["printing_id"], finish="nonfoil",
            order_id=oid,
        ))
        conn.commit()

        entry = collection_repo.get(cid)
        assert entry.order_id == oid

    def test_update_order_id(self, repos):
        order_repo = repos["order_repo"]
        collection_repo = repos["collection_repo"]
        conn = repos["conn"]

        cid = collection_repo.add(CollectionEntry(
            id=None, printing_id=_TEST_PRINTING["printing_id"], finish="nonfoil",
        ))
        conn.commit()

        entry = collection_repo.get(cid)
        assert entry.order_id is None

        oid = order_repo.add(Order(id=None, order_number="UPD-1", source="tcgplayer"))
        entry.order_id = oid
        collection_repo.update(entry)
        conn.commit()

        entry = collection_repo.get(cid)
        assert entry.order_id == oid


def _seed_dfc_and_art(conn):
    """Art Series cards named exactly like a DFC's front face, plus the DFCs."""
    sets = [("isd", "Innistrad"), ("amid", "Midnight Hunt Art Series"),
            ("ainr", "Innistrad Remastered Art Series"), ("other", "Other Set")]
    for code, name in sets:
        conn.execute("INSERT OR IGNORE INTO sets (set_code, set_name) VALUES (?, ?)", (code, name))
    rows = [
        ("art-delver", "Delver of Secrets", "amid", "21", "art_series"),
        ("dfc-delver", "Delver of Secrets // Insectile Aberration", "isd", "51", "transform"),
        ("art-bloodline", "Bloodline Keeper", "ainr", "23", "art_series"),
        ("dfc-bloodline", "Bloodline Keeper // Lord of Lineage", "isd", "90", "transform"),
    ]
    for oid, name, set_code, cn, layout in rows:
        conn.execute("INSERT INTO cards (oracle_id, name) VALUES (?, ?)", (oid, name))
        conn.execute(
            "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, layout) "
            "VALUES (?, ?, ?, ?, 'common', ?)",
            (f"p-{set_code}-{cn}", oid, set_code, cn, layout),
        )
    conn.commit()


def _tcg_order(number, *items):
    return ParsedOrder(
        order_number=number, source="tcgplayer", seller_name="S",
        items=[ParsedOrderItem(card_name=n, set_hint=h) for n, h in items],
    )


class TestDoubleFacedVersusArtSeries:
    def _resolve(self, repos, order):
        return resolve_orders(
            [order], repos["card_repo"], repos["set_repo"], repos["printing_repo"]
        )

    def test_front_face_line_resolves_to_the_set_printing_not_the_art_card(self, repos):
        _seed_dfc_and_art(repos["conn"])
        resolved = self._resolve(repos, _tcg_order(
            "DFC-1", ("Delver of Secrets", "Innistrad"), ("Bloodline Keeper", "Innistrad")))
        got = [(i.set_code, i.collector_number, i.error) for i in resolved[0].items]
        assert got == [("isd", "51", None), ("isd", "90", None)]

        commit_orders(resolved, repos["order_repo"], repos["collection_repo"], repos["conn"])
        rows = repos["conn"].execute(
            "SELECT printing_id FROM collection ORDER BY printing_id").fetchall()
        assert [r[0] for r in rows] == ["p-isd-51", "p-isd-90"]

    def test_set_with_no_printing_still_avoids_art_card_and_reports_it(self, repos):
        _seed_dfc_and_art(repos["conn"])
        resolved = self._resolve(repos, _tcg_order("DFC-2", ("Delver of Secrets", "Other Set")))
        item = resolved[0].items[0]
        assert (item.set_code, item.collector_number) == ("isd", "51")
        assert "Delver of Secrets" in item.error and "Other Set" in item.error

        summary = commit_orders(
            resolved, repos["order_repo"], repos["collection_repo"], repos["conn"])
        assert summary["cards_added"] == 1
        assert summary["errors"] == [item.error]

    def test_ordinary_card_with_set_hint_resolves_without_error(self, repos):
        resolved = self._resolve(repos, _tcg_order("DFC-3", ("Test Card Alpha", "Test Set")))
        item = resolved[0].items[0]
        assert item.printing_id == "test-printing-001"
        assert item.error is None
