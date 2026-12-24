"""Order resolve marks each order new / unchanged / changed; commit adds only missing copies."""

import sqlite3
import tempfile

import pytest

from mtg_collector.db.schema import init_db
from tests.legacy_handler import bare_handler


@pytest.fixture
def db_path():
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as f:
        path = f.name
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
    conn.execute("INSERT INTO cards (oracle_id, name) VALUES ('o1', 'Local Card')")
    conn.execute("INSERT INTO cards (oracle_id, name) VALUES ('o2', 'Other Card')")
    for pid, oid, cn in (("p1", "o1", "1"), ("p2", "o2", "2")):
        conn.execute(
            "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes) "
            "VALUES (?, ?, 'tst', ?, 'R', '[\"nonfoil\", \"foil\"]')", (pid, oid, cn),
        )
    conn.commit()
    conn.close()
    return path


def _call(db_path, method, body):
    h = bare_handler()
    h.db_path = db_path
    out = []
    h._send_json = lambda obj, status=200: out.append(obj)
    h._read_json_body = lambda: body
    getattr(h, method)()
    return out[0]


def _resolve(db_path, orders):
    return _call(db_path, "_api_order_resolve", {"orders": orders})


def _commit(db_path, orders):
    return _call(db_path, "_api_order_commit", {"orders": orders})


def _item(name="Local Card", cn="1", qty=1, price=1.5, foil=False):
    return {
        "card_name": name, "set_hint": "Test Set", "collector_number": cn,
        "condition": "Near Mint", "foil": foil, "quantity": qty, "price": price,
    }


def _order(n, items=None, total=None, **kw):
    items = items if items is not None else [_item()]
    total = total if total is not None else sum(i["price"] * i["quantity"] for i in items)
    return {"order_number": n, "seller_name": "Seller", "source": "tcgplayer",
            "subtotal": total, "shipping": 0.0, "tax": 0.0, "total": total,
            "items": items, **kw}


def _store(db_path, orders):
    """Store orders by resolving then committing them, as the page does."""
    resolved = _resolve(db_path, orders)
    return _commit(db_path, resolved)


def _rows(db_path, order_number, printing_id="p1"):
    conn = sqlite3.connect(db_path)
    n = conn.execute(
        "SELECT COUNT(*) FROM collection c JOIN orders o ON o.id=c.order_id "
        "WHERE o.order_number=? AND c.printing_id=?", (order_number, printing_id),
    ).fetchone()[0]
    conn.close()
    return n


def test_resolve_marks_stored_unchanged_and_commit_skips_them(db_path):
    stored = [_order(f"ORD-{i}") for i in range(25)]
    assert _store(db_path, stored)["orders_created"] == 25
    new = _order("ORD-NEW", [_item(qty=2)])
    resolved = _resolve(db_path, stored + [new])
    states = [o["import_state"] for o in resolved]
    assert states == ["unchanged"] * 25 + ["new"]
    summary = _commit(db_path, resolved)
    assert summary["orders_created"] == 1
    assert summary["orders_skipped"] == 25
    assert summary["orders_updated"] == 0
    assert summary["cards_added"] == 2


def test_changed_quantity_adds_only_the_missing_copy_once(db_path):
    order = _order("ORD-Q", [_item(qty=2)])
    _store(db_path, [order])
    conn = sqlite3.connect(db_path)
    conn.execute("DELETE FROM collection WHERE id = (SELECT MIN(id) FROM collection)")
    conn.commit()
    conn.close()
    resolved = _resolve(db_path, [order])
    assert resolved[0]["import_state"] == "changed"
    (diff,) = resolved[0]["differences"]
    assert (diff["kind"], diff["card_name"], diff["stored"], diff["pasted"]) == ("quantity", "Local Card", 1, 2)
    assert (diff["set_code"], diff["collector_number"]) == ("tst", "1")
    summary = _commit(db_path, resolved)
    assert (summary["cards_added"], summary["orders_updated"], summary["orders_skipped"]) == (1, 1, 0)
    assert _rows(db_path, "ORD-Q") == 2
    again = _commit(db_path, _resolve(db_path, [order]))
    assert again["cards_added"] == 0
    assert _rows(db_path, "ORD-Q") == 2


def test_client_sent_state_is_not_trusted(db_path):
    order = _order("ORD-T")
    _store(db_path, [order])
    resolved = _resolve(db_path, [order])
    resolved[0]["import_state"] = "new"
    summary = _commit(db_path, resolved)
    assert summary["orders_created"] == 0
    assert _rows(db_path, "ORD-T") == 1


def test_price_or_total_difference_is_changed_but_adds_nothing(db_path):
    _store(db_path, [_order("ORD-P"), _order("ORD-TOT")])
    repriced = _order("ORD-P", [_item(price=2.0)], total=1.5)
    retotal = _order("ORD-TOT", total=9.99)
    resolved = _resolve(db_path, [repriced, retotal])
    assert [o["import_state"] for o in resolved] == ["changed", "changed"]
    assert [d["kind"] for d in resolved[0]["differences"]] == ["price"]
    assert [(d["kind"], d["field"]) for d in resolved[1]["differences"]] == [("total", "subtotal"), ("total", "total")]
    summary = _commit(db_path, resolved)
    assert summary["cards_added"] == 0
    assert summary["orders_skipped"] == 2
    assert _rows(db_path, "ORD-P") == 1


def _stored_order(db_path, number):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM orders WHERE order_number = ?", (number,)).fetchone()
    conn.close()
    return dict(row)


def test_shipping_difference_alone_is_changed_and_commit_applies_it(db_path):
    _store(db_path, [_order("ORD-S", shipping_status="not_confirmed", estimated_delivery="2026-12-09")])
    pasted = _order("ORD-S", shipping_status="shipped", tracking_number="AC1",
                    tracking_url="https://tcgp.shipment.co/track/AC1", estimated_delivery="2026-12-12")
    resolved = _resolve(db_path, [pasted])
    assert resolved[0]["import_state"] == "changed"
    assert {d["field"] for d in resolved[0]["differences"]} == {
        "shipping_status", "tracking_number", "estimated_delivery"}
    summary = _commit(db_path, resolved)
    assert (summary["orders_updated"], summary["cards_added"]) == (1, 0)
    stored = _stored_order(db_path, "ORD-S")
    assert (stored["shipping_status"], stored["tracking_number"], stored["tracking_url"],
            stored["estimated_delivery"]) == (
        "shipped", "AC1", "https://tcgp.shipment.co/track/AC1", "2026-12-12")


def test_a_paste_that_states_no_shipping_leaves_the_stored_values(db_path):
    _store(db_path, [_order("ORD-K", shipping_status="shipped", tracking_number="AC1")])
    resolved = _resolve(db_path, [_order("ORD-K")])
    assert resolved[0]["import_state"] == "unchanged"
    _commit(db_path, resolved)
    assert _stored_order(db_path, "ORD-K")["tracking_number"] == "AC1"


def test_a_canceled_order_releases_its_on_order_copies_and_holds(db_path):
    from mtg_collector.db.models import CubeRepository

    _store(db_path, [_order("ORD-C", [_item(qty=2)], shipping_status="not_confirmed")])
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ids = [r[0] for r in conn.execute("SELECT id FROM collection ORDER BY id")]
    conn.execute("UPDATE collection SET status = 'owned' WHERE id = ?", (ids[1],))
    cube = CubeRepository(conn).add({"name": "Hold"})
    CubeRepository(conn).hold_copies(cube, [ids[0]])
    conn.commit()
    conn.close()

    canceled = _order("ORD-C", [_item(qty=2)], shipping_status="canceled")
    summary = _commit(db_path, _resolve(db_path, [canceled]))
    assert summary["cards_added"] == 0
    assert _count(db_path, "SELECT id FROM collection") == ids[1]  # only the received copy stays
    assert _count(db_path, "SELECT COUNT(*) FROM cube_copies") == 0
    # The same canceled page again adds nothing.
    again = _commit(db_path, _resolve(db_path, [canceled]))
    assert (again["cards_added"], again["orders_updated"]) == (0, 0)
    assert _count(db_path, "SELECT COUNT(*) FROM collection") == 1


def test_a_new_canceled_order_adds_no_copies(db_path):
    summary = _store(db_path, [_order("ORD-N", shipping_status="canceled")])
    assert (summary["orders_created"], summary["cards_added"]) == (1, 0)


def test_every_way_of_canceling_releases_the_copies(db_path):
    from mtg_collector.db.models import OrderRepository

    _store(db_path, [_order("ORD-E", shipping_status="not_confirmed")])
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    repo = OrderRepository(conn)
    order = repo.find("ORD-E", "Seller")
    assert repo.update_fields(order.id, {"shipping_status": "canceled"})
    assert conn.execute("SELECT COUNT(*) FROM collection").fetchone()[0] == 0
    with pytest.raises(ValueError):
        repo.update_fields(order.id, {"shipping_status": "Delivered"})
    conn.close()


@pytest.mark.parametrize("version,status", [(71, "canceled"), (69, "Canceled")],
                         ids=["already an enum", "still free text"])
@pytest.mark.parametrize("foreign_keys", [True, False], ids=["one file", "split"])
def test_migrating_lets_go_of_what_a_canceled_order_still_had_on_order(
        db_path, version, status, foreign_keys):
    """#968: v70 wrote ``canceled`` from the old text and left the copies ``ordered``."""
    from mtg_collector.db.models import CubeRepository

    _store(db_path, [_order("ORD-X", [_item(qty=4)], shipping_status="not_confirmed"),
                     _order("ORD-Y", [_item(name="Other Card", cn="2", qty=2)],
                            shipping_status="shipped")])
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    received, loose, in_cube, in_deck = [r[0] for r in conn.execute(
        "SELECT c.id FROM collection c JOIN orders o ON o.id = c.order_id "
        "WHERE o.order_number = 'ORD-X' ORDER BY c.id")]
    conn.execute("UPDATE collection SET status = 'owned' WHERE id = ?", (received,))
    cube = CubeRepository(conn).add({"name": "Hold"})
    CubeRepository(conn).hold_copies(cube, [in_cube])
    deck = conn.execute("INSERT INTO decks (name, created_at, updated_at) "
                        "VALUES ('D', 'then', 'then')").lastrowid
    conn.execute("INSERT INTO deck_cards (deck_id, printing_id, collection_id) "
                 "VALUES (?, 'p1', ?)", (deck, in_deck))
    # As that upgrade found it (free text) or left it: canceled, by a write that touched no copy.
    conn.execute("PRAGMA ignore_check_constraints = ON")
    conn.execute("UPDATE orders SET shipping_status = ? WHERE order_number = 'ORD-X'", (status,))
    conn.execute("DELETE FROM schema_version")
    conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (?, 'then')", (version,))
    conn.commit()
    conn.execute(f"PRAGMA foreign_keys = {'ON' if foreign_keys else 'OFF'}")

    init_db(conn)

    left = [tuple(r) for r in conn.execute(
        "SELECT o.order_number, c.status, COUNT(*) FROM collection c "
        "JOIN orders o ON o.id = c.order_id GROUP BY 1, 2 ORDER BY 1")]
    assert left == [("ORD-X", "owned", 1), ("ORD-Y", "ordered", 2)]
    assert conn.execute("SELECT id FROM collection WHERE status = 'owned'").fetchone()[0] == received
    assert conn.execute("SELECT COUNT(*) FROM cube_copies").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM deck_cards").fetchone()[0] == 0
    assert [r[0] for r in conn.execute(
        "SELECT card_count FROM batches ORDER BY name")] == [1, 2]
    conn.close()


def test_unresolved_item_takes_no_part_in_comparison(db_path):
    _store(db_path, [_order("ORD-U")])
    order = _order("ORD-U", [_item(), _item(name="No Such Card", cn="99")], total=1.5)
    resolved = _resolve(db_path, [order])
    assert resolved[0]["import_state"] == "unchanged"
    assert any(i["error"] for i in resolved[0]["items"])


def _count(db_path, sql, *args):
    conn = sqlite3.connect(db_path)
    v = conn.execute(sql, args).fetchone()[0]
    conn.close()
    return v


def test_item_only_in_paste_is_added_on_stored_order_and_batch(db_path):
    _store(db_path, [_order("ORD-A")])
    pasted = _order("ORD-A", [_item(), _item(name="Other Card", cn="2", price=2.0)], total=3.5)
    resolved = _resolve(db_path, [pasted])
    diffs = [d for d in resolved[0]["differences"] if d["kind"] == "missing_in_stored"]
    assert [(d["card_name"], d["stored"], d["pasted"]) for d in diffs] == [("Other Card", 0, 1)]
    batch_before = _count(db_path, "SELECT card_count FROM batches WHERE name LIKE 'Order ORD-A%'")
    summary = _commit(db_path, resolved)
    assert (summary["cards_added"], summary["orders_updated"]) == (1, 1)
    assert len(summary["collection_ids"]) == 1
    assert _rows(db_path, "ORD-A", "p2") == 1
    assert _count(
        db_path,
        "SELECT card_count FROM batches WHERE name LIKE 'Order ORD-A%'",
    ) == batch_before + 1
    assert _count(
        db_path,
        "SELECT batch_id FROM collection WHERE printing_id='p2'",
    ) == _count(db_path, "SELECT id FROM batches WHERE name LIKE 'Order ORD-A%'")


def test_item_only_in_stored_is_changed_but_adds_nothing(db_path):
    _store(db_path, [_order("ORD-B", [_item(), _item(name="Other Card", cn="2", price=2.0)])])
    pasted = _order("ORD-B", [_item()], total=3.5)
    resolved = _resolve(db_path, [pasted])
    assert resolved[0]["import_state"] == "changed"
    assert "missing_in_paste" in [d["kind"] for d in resolved[0]["differences"]]
    summary = _commit(db_path, resolved)
    assert (summary["cards_added"], summary["orders_updated"], summary["orders_skipped"]) == (0, 0, 1)


def test_quantity_and_price_differences_are_both_reported(db_path):
    _store(db_path, [_order("ORD-QP")])
    resolved = _resolve(db_path, [_order("ORD-QP", [_item(qty=2, price=2.0)], total=4.0)])
    kinds = sorted(d["kind"] for d in resolved[0]["differences"] if d["kind"] != "total")
    assert kinds == ["price", "quantity"]


def test_an_order_typed_by_hand_is_recorded_with_its_copies_on_order(db_path):
    made = _call(db_path, "_api_order_create", {
        "seller_name": "Arts", "order_number": "H1", "total": 4.5,
        "lines": "2 Local Card (TST) 1 2.25\n\n1 Other Card (tst) 2 *F*"})

    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT printing_id, finish, status, purchase_price FROM collection "
        "WHERE order_id = ? ORDER BY id", (made["id"],)).fetchall()
    conn.close()
    assert rows == [("p1", "nonfoil", "ordered", 2.25)] * 2 + [("p2", "foil", "ordered", None)]


@pytest.mark.parametrize("body, refusal", [
    ({"lines": "1 Local Card (TST) 1"}, "Seller is required"),
    ({"seller_name": "A", "lines": ""}, "at least one card line"),
    ({"seller_name": "A", "lines": "1 Local Card (TST) 1\n1 Local Card (TST) 2"}, "Other Card, not Local Card"),
    ({"seller_name": "A", "lines": "1 Local Card (TST) 9"}, "no card TST 9"),
    ({"seller_name": "A", "lines": "Local Card"}, "Line 1"),
])
def test_a_bad_hand_order_is_refused_and_records_nothing(db_path, body, refusal):
    assert refusal in _call(db_path, "_api_order_create", body)["error"]
    assert _count(db_path, "SELECT COUNT(*) FROM orders") == 0
    assert _count(db_path, "SELECT COUNT(*) FROM collection") == 0


def test_a_hand_order_already_recorded_is_refused(db_path):
    body = {"seller_name": "Arts", "order_number": "H1", "lines": "1 Local Card (TST) 1"}
    _call(db_path, "_api_order_create", body)
    assert "already recorded" in _call(db_path, "_api_order_create", body)["error"]
    assert _count(db_path, "SELECT COUNT(*) FROM orders") == 1
