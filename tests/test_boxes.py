"""Boxes: a container for copies, recorded instead of a binder (sp-jmr1bo).

Through the HTTP routes a caller uses, the store itself for the constraint, and the
migration that adds them.

To run: uv run pytest tests/test_boxes.py -v
"""

import sqlite3

import pytest

from mtg_collector.db.models import (
    Card,
    CardRepository,
    CollectionEntry,
    CollectionRepository,
    DeckRepository,
    Printing,
    PrintingRepository,
    Set,
    SetRepository,
)
from mtg_collector.db.schema import SCHEMA_VERSION, get_current_version, init_db
from tests.legacy_handler import bare_handler
from tests.mcp_world import provider, template, world  # noqa: F401 (fixtures)


def call(db_path, method, url, body=None):
    """One request through the handler's own dispatch: (status, body)."""
    handler = bare_handler()
    handler.db_path = db_path
    handler.path = url
    out = []
    handler._send_json = lambda obj, status=200: out.append((status, obj))
    handler._read_json_body = lambda: body
    handler._send_body = lambda body, *a, **k: out.append((200, body))
    getattr(handler, f"do_{method}")()
    return out[-1]


@pytest.fixture
def db_path(tmp_path):
    """One card, three owned copies."""
    path = str(tmp_path / "boxes.sqlite")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    SetRepository(conn).upsert(Set(set_code="tst", set_name="Test Set"))
    CardRepository(conn).upsert(Card(oracle_id="o1", name="Lightning Bolt"))
    PrintingRepository(conn).upsert(
        Printing(printing_id="p1", oracle_id="o1", set_code="tst", collector_number="1"))
    for _ in range(3):
        CollectionRepository(conn).add(
            CollectionEntry(id=None, printing_id="p1", finish="nonfoil", source="test"))
    conn.commit()
    conn.close()
    return path


def query(db_path, sql, params=()):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def places(db_path):
    """{copy id: (binder_id, box_id)}."""
    return {r["id"]: (r["binder_id"], r["box_id"]) for r in
            query(db_path, "SELECT id, binder_id, box_id FROM collection ORDER BY id")}


def make(db_path, kind, name):
    status, out = call(db_path, "POST", f"/api/{kind}", {"name": name})
    assert status == 201, out
    return out["id"]


def test_a_box_is_created_filled_and_named_on_each_copy(db_path):
    status, box = call(db_path, "POST", "/api/boxes", {"name": "Shoebox", "description": "bulk"})
    assert status == 201
    assert (box["name"], box["description"], box["card_count"]) == ("Shoebox", "bulk", 0)
    status, out = call(db_path, "POST", f"/api/boxes/{box['id']}/cards", {"collection_ids": [1, 2]})
    assert (status, out["count"]) == (200, 2)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    copies = CollectionRepository(conn).copies_of("p1")
    conn.close()
    assert [(c["box_id"], c["box_name"]) for c in copies] == [
        (box["id"], "Shoebox"), (box["id"], "Shoebox"), (None, None)]
    _, web = call(db_path, "GET", "/api/collection/copies?printing_id=p1")
    assert sorted((c["id"], c["box_name"]) for c in web) == [
        (1, "Shoebox"), (2, "Shoebox"), (3, None)]


def test_boxes_are_listed_read_updated_and_deleted_leaving_their_copies(db_path):
    box = make(db_path, "boxes", "B")
    make(db_path, "boxes", "A")
    call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [1]})
    _, listed = call(db_path, "GET", "/api/boxes")
    assert [(b["name"], b["card_count"]) for b in listed] == [("A", 0), ("B", 1)]
    _, cards = call(db_path, "GET", f"/api/boxes/{box}/cards")
    assert [(c["id"], c["name"]) for c in cards] == [(1, "Lightning Bolt")]

    status, updated = call(db_path, "PUT", f"/api/boxes/{box}", {"name": "C", "description": "d"})
    assert (status, updated["name"], updated["description"]) == (200, "C", "d")
    assert call(db_path, "PUT", f"/api/boxes/{box}", {"name": ""})[0] == 400

    assert call(db_path, "DELETE", f"/api/boxes/{box}")[0] == 200
    assert places(db_path) == {1: (None, None), 2: (None, None), 3: (None, None)}
    assert query(db_path, "SELECT collection_id, from_box_id, note FROM movement_log "
                          "ORDER BY id DESC LIMIT 1") == [
        {"collection_id": 1, "from_box_id": box, "note": "box deleted"}]
    assert call(db_path, "GET", f"/api/boxes/{box}")[0] == 404
    assert call(db_path, "PUT", f"/api/boxes/{box}", {"name": "x"})[0] == 404
    assert call(db_path, "DELETE", f"/api/boxes/{box}")[0] == 404
    assert call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [1]})[0] == 404
    assert call(db_path, "POST", "/api/boxes", {})[0] == 400


def test_a_copy_moves_from_a_binder_into_a_box_and_back(db_path):
    binder = make(db_path, "binders", "Rares")
    box = make(db_path, "boxes", "Bulk")
    call(db_path, "POST", f"/api/binders/{binder}/cards", {"collection_ids": [1]})

    status, out = call(db_path, "POST", f"/api/boxes/{box}/cards/move", {"collection_ids": [1]})
    assert (status, out["count"]) == (200, 1)
    assert places(db_path)[1] == (None, box)

    status, _ = call(db_path, "POST", f"/api/binders/{binder}/cards/move", {"collection_ids": [1]})
    assert status == 200
    assert places(db_path)[1] == (binder, None)

    history = query(db_path, "SELECT from_binder_id, to_binder_id, from_box_id, to_box_id "
                             "FROM movement_log WHERE collection_id = 1 ORDER BY id")
    assert [tuple(h.values()) for h in history] == [
        (None, binder, None, None), (binder, None, None, box), (None, binder, box, None)]


def test_adding_a_copy_something_else_holds_is_refused_and_changes_nothing(db_path):
    binder = make(db_path, "binders", "Rares")
    box = make(db_path, "boxes", "Bulk")
    other = make(db_path, "boxes", "Other")
    call(db_path, "POST", f"/api/binders/{binder}/cards", {"collection_ids": [1]})
    call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [2]})

    for target, ids in ((f"/api/boxes/{other}", [3, 1]), (f"/api/boxes/{other}", [3, 2]),
                        (f"/api/binders/{binder}", [3, 2])):
        status, out = call(db_path, "POST", f"{target}/cards", {"collection_ids": ids})
        assert status == 409, out
    assert call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [999]})[0] == 409
    assert call(db_path, "POST", f"/api/boxes/{box}/cards/move", {"collection_ids": [999]})[0] == 409
    assert call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": "1"})[0] == 400
    assert places(db_path) == {1: (binder, None), 2: (None, box), 3: (None, None)}


def test_removing_a_copy_that_is_not_in_the_box_is_refused(db_path):
    box = make(db_path, "boxes", "Bulk")
    other = make(db_path, "boxes", "Other")
    call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [1]})
    status, out = call(db_path, "DELETE", f"/api/boxes/{other}/cards", {"collection_ids": [1]})
    assert status == 409 and "not in this box" in out["error"], out
    status, out = call(db_path, "DELETE", f"/api/boxes/{box}/cards", {"collection_ids": [1]})
    assert (status, out["count"]) == (200, 1)
    assert places(db_path)[1] == (None, None)


def test_the_store_refuses_a_copy_in_both_a_binder_and_a_box(db_path):
    binder = make(db_path, "binders", "Rares")
    box = make(db_path, "boxes", "Bulk")
    conn = sqlite3.connect(db_path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE collection SET binder_id = ?, box_id = ? WHERE id = 1", (binder, box))
    conn.execute("UPDATE collection SET box_id = ? WHERE id = 1", (box,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE collection SET binder_id = ? WHERE id = 1", (binder,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO collection (printing_id, finish, acquired_at, source, "
                     "binder_id, box_id) VALUES ('p1', 'nonfoil', 'now', 't', ?, ?)",
                     (binder, box))
    conn.close()


def test_a_boxed_copy_is_not_free_until_it_leaves_the_box(db_path):
    box = make(db_path, "boxes", "Bulk")
    call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [1, 2, 3]})
    _, found = call(db_path, "GET", "/api/collection?q=is:unassigned")
    assert found["rows"] == []
    _, found = call(db_path, "GET", "/api/collection?q=bolt")
    assert [(r["box_id"], r["box_name"]) for r in found["rows"]] == [(box, "Bulk")]
    _, found = call(db_path, "GET", "/api/collection?q=bolt&expand=copies")
    assert [r["box_id"] for r in found["rows"]] == [box] * 3

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    decks = DeckRepository(conn)
    conn.execute("INSERT INTO decks (name, state_id, created_at, updated_at) "
                 "VALUES ('D', 1, 'x', 'x')")
    deck = conn.execute("SELECT id FROM decks").fetchone()[0]
    with pytest.raises(ValueError):
        decks.add_cards(deck, [1])
    # Moving a copy into a deck takes it out of its box, as it does out of a binder.
    decks.move_cards([1], deck)
    conn.commit()
    conn.close()
    assert places(db_path)[1] == (None, None)

    # And a move into a box takes it out of the deck.
    assert call(db_path, "POST", f"/api/boxes/{box}/cards/move", {"collection_ids": [1]})[0] == 200
    assert query(db_path, "SELECT 1 FROM deck_cards") == []


def test_a_grouped_row_names_no_box_unless_every_copy_is_in_it(db_path):
    box = make(db_path, "boxes", "Bulk")
    call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [1]})
    _, found = call(db_path, "GET", "/api/collection?q=bolt")
    assert [(r["qty"], r.get("box_id"), r.get("box_name")) for r in found["rows"]] == [(3, None, None)]


def test_moving_a_copy_already_in_a_binder_leaves_its_cube_hold_alone(db_path):
    """A binder copy a cube also holds (the binder move never ended a hold) moves
    between containers as it moves between binders."""
    binder = make(db_path, "binders", "Rares")
    box = make(db_path, "boxes", "Bulk")
    cube = make(db_path, "cubes", "C")
    assert call(db_path, "POST", f"/api/cubes/{cube}/hold", {"copy_ids": [1]})[0] == 200
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE collection SET binder_id = ? WHERE id = 1", (binder,))
    conn.commit()
    conn.close()

    assert call(db_path, "POST", f"/api/boxes/{box}/cards/move", {"collection_ids": [1]})[0] == 200
    assert places(db_path)[1] == (None, box)
    assert query(db_path, "SELECT cube_id FROM cube_copies WHERE collection_id = 1") == [
        {"cube_id": cube}]


@pytest.mark.parametrize("kind", ["boxes", "binders"])
def test_a_copy_a_cube_holds_is_not_moved_into_a_container(db_path, kind):
    target = make(db_path, kind, "T")
    cube = make(db_path, "cubes", "C")
    assert call(db_path, "POST", f"/api/cubes/{cube}/hold", {"copy_ids": [1]})[0] == 200
    status, out = call(db_path, "POST", f"/api/{kind}/{target}/cards/move",
                       {"collection_ids": [1, 2]})
    assert status == 409 and "cube" in out["error"], out
    assert places(db_path) == {1: (None, None), 2: (None, None), 3: (None, None)}


def test_a_cube_names_the_box_holding_a_copy_elsewhere(db_path):
    box = make(db_path, "boxes", "Bulk")
    call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [1]})
    cube = make(db_path, "cubes", "C")
    status, out = call(db_path, "POST", f"/api/cubes/{cube}/hold", {"copy_ids": [1]})
    assert status == 400 and "in a box" in out["error"], out
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO cube_lines (cube_id, oracle_id, qty) VALUES (?, 'o1', 1)", (cube,))
    conn.commit()
    conn.close()
    _, doc = call(db_path, "GET", f"/api/cubes/{cube}")
    assert [c["holder"] for c in doc["lines"][0]["elsewhere"]] == [
        {"kind": "box", "id": box, "name": "Bulk"}]


def test_the_v64_migration_adds_boxes_and_leaves_copies_as_they_were(db_path):
    binder = make(db_path, "binders", "Rares")
    call(db_path, "POST", f"/api/binders/{binder}/cards", {"collection_ids": [1]})
    before = query(db_path, "SELECT * FROM collection ORDER BY id")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        "DROP INDEX idx_collection_box;"
        "ALTER TABLE collection DROP COLUMN box_id;"
        "ALTER TABLE movement_log DROP COLUMN from_box_id;"
        "ALTER TABLE movement_log DROP COLUMN to_box_id;"
        "DROP TABLE boxes;"
        "DELETE FROM schema_version;"
        "INSERT INTO schema_version (version, applied_at) VALUES (63, 'x');")
    init_db(conn)
    assert get_current_version(conn) == SCHEMA_VERSION
    conn.close()
    after = query(db_path, "SELECT * FROM collection ORDER BY id")
    assert after == before
    assert [r["box_id"] for r in after] == [None, None, None]
    make(db_path, "boxes", "Bulk")
    with pytest.raises(sqlite3.IntegrityError):
        sqlite3.connect(db_path).execute("UPDATE collection SET box_id = 1 WHERE id = 1")


def run(db_path, sql, params=()):
    conn = sqlite3.connect(db_path)
    conn.execute(sql, params)
    conn.commit()
    conn.close()


def deck_holding(db_path, copy_id):
    """A constructed deck holding one copy."""
    status, deck = call(db_path, "POST", "/api/decks", {"name": "D", "state": "constructed"})
    assert status == 201, deck
    status, out = call(db_path, "POST", f"/api/decks/{deck['id']}/cards",
                       {"collection_ids": [copy_id]})
    assert status == 200, out
    return deck["id"]


def box_holding(db_path, *copy_ids):
    box = make(db_path, "boxes", "Bulk")
    call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": list(copy_ids)})
    return box


def test_a_swapped_in_copy_leaves_its_box_and_history_says_so(db_path):
    deck = deck_holding(db_path, 1)
    box = box_holding(db_path, 2)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    DeckRepository(conn).swap_copy(deck, 1, 2)
    conn.commit()
    conn.close()
    assert places(db_path)[2] == (None, None)
    _, history = call(db_path, "GET", "/api/collection/2/history")
    assert [e["from_box_name"] for e in history["combined"] if e["type"] != "status"][-1] == "Bulk"
    assert query(db_path, "SELECT from_box_id FROM movement_log ORDER BY id DESC LIMIT 1") == [
        {"from_box_id": box}]


def test_a_boxed_copy_moved_to_a_deck_leaves_its_box_and_history_says_so(db_path):
    box_holding(db_path, 2)
    status, deck = call(db_path, "POST", "/api/decks", {"name": "D", "state": "constructed"})
    assert status == 201, deck
    status, out = call(db_path, "POST", f"/api/decks/{deck['id']}/cards/move",
                       {"collection_ids": [2]})
    assert status == 200, out
    assert places(db_path)[2] == (None, None)
    _, history = call(db_path, "GET", "/api/collection/2/history")
    assert [e["from_box_name"] for e in history["combined"] if e["type"] != "status"][-1] == "Bulk"


@pytest.mark.parametrize("batch_type", ["deck_acquire", "jumpstart_crack"])
def test_a_batch_with_a_boxed_copy_is_not_reversed(db_path, batch_type):
    run(db_path, "INSERT INTO batches (batch_uuid, batch_type, created_at) VALUES ('u', ?, 'now')",
        (batch_type,))
    run(db_path, "UPDATE collection SET batch_id = 1 WHERE id = 1")
    box_holding(db_path, 1)
    status, out = call(db_path, "DELETE", "/api/batches/1")
    assert status == 409, out
    assert len(query(db_path, "SELECT 1 FROM collection")) == 3


def test_a_boxed_copy_is_not_offered_as_a_blingier_replacement(db_path):
    run(db_path, "UPDATE collection SET finish = 'foil' WHERE id = 2")
    run(db_path, "UPDATE collection SET status = 'sold' WHERE id = 3")
    deck = deck_holding(db_path, 1)
    box = box_holding(db_path, 2)
    status, out = call(db_path, "POST", f"/api/deck-builder/{deck}/bling", {"dry_run": True})
    assert (status, out["swaps"]) == (200, [])
    call(db_path, "DELETE", f"/api/boxes/{box}/cards", {"collection_ids": [2]})
    _, out = call(db_path, "POST", f"/api/deck-builder/{deck}/bling", {"dry_run": True})
    assert [(s["old_id"], s["new_id"]) for s in out["swaps"]] == [(1, 2)]


def planned_deck_with_a_blingier_copy_put_away(db_path, state, kind):
    """A planned deck holding copy 1; copy 2, the foil, is in a binder or box."""
    run(db_path, "UPDATE collection SET finish = 'foil' WHERE id = 2")
    run(db_path, "UPDATE collection SET status = 'sold' WHERE id = 3")
    status, deck = call(db_path, "POST", "/api/decks", {"name": "D", "state": state})
    assert status == 201, deck
    status, out = call(db_path, "POST", f"/api/decks/{deck['id']}/cards", {"collection_ids": [1]})
    assert status == 200, out
    container = make(db_path, kind, "Put away")
    status, out = call(db_path, "POST", f"/api/{kind}/{container}/cards", {"collection_ids": [2]})
    assert status == 200, out
    return deck["id"], container


@pytest.mark.parametrize("kind", ["boxes", "binders"])
@pytest.mark.parametrize("state", ["idea", "ready"])
def test_a_planned_deck_is_not_offered_a_copy_in_a_binder_or_box(db_path, state, kind):
    deck, container = planned_deck_with_a_blingier_copy_put_away(db_path, state, kind)
    status, out = call(db_path, "POST", f"/api/deck-builder/{deck}/bling", {"dry_run": True})
    assert (status, out["swaps"]) == (200, [])
    call(db_path, "DELETE", f"/api/{kind}/{container}/cards", {"collection_ids": [2]})
    _, out = call(db_path, "POST", f"/api/deck-builder/{deck}/bling", {"dry_run": True})
    assert [(s["old_id"], s["new_id"]) for s in out["swaps"]] == [(1, 2)]


def test_applying_a_bling_upgrade_leaves_a_boxed_copy_in_its_box_only(db_path):
    deck, box = planned_deck_with_a_blingier_copy_put_away(db_path, "idea", "boxes")
    status, out = call(db_path, "POST", f"/api/deck-builder/{deck}/bling", {"dry_run": False})
    assert status == 200, out
    assert query(db_path, "SELECT collection_id FROM deck_cards") == [{"collection_id": 1}]
    assert places(db_path)[2] == (None, box)


def test_deck_completeness_names_the_box_of_a_missing_card(db_path):
    box_holding(db_path, 1)
    _, deck = call(db_path, "POST", "/api/decks", {"name": "D", "state": "constructed"})
    run(db_path, "INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity) "
                 "VALUES (?, 'p1', 'mainboard', 1)", (deck["id"],))
    _, result = call(db_path, "GET", f"/api/decks/{deck['id']}/completeness")
    assert [(loc["collection_id"], loc["box_name"]) for loc in result["missing"][0]["locations"]] == [
        (1, "Bulk"), (2, None), (3, None)]


def test_a_box_is_valued_at_the_shown_prices_of_the_copies_you_still_have(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO latest_prices (set_code, collector_number, source, price_type, price,"
                 " observed_at) VALUES ('tst', '1', 'tcgplayer', 'normal', 2.5, '2026-01-01')")
    conn.execute("UPDATE collection SET purchase_price = 100")
    conn.commit()
    conn.close()
    box = call(db_path, "POST", "/api/boxes", {"name": "Shoebox"})[1]["id"]
    call(db_path, "POST", f"/api/boxes/{box}/cards", {"collection_ids": [1, 2]})
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE collection SET status = 'sold' WHERE id = 2")
    conn.commit()
    conn.close()

    assert call(db_path, "GET", f"/api/boxes/{box}")[1]["total_value"] == 2.5
    assert call(db_path, "GET", "/api/boxes")[1][0]["total_value"] == 2.5
    rows = call(db_path, "GET", f"/api/boxes/{box}/cards")[1]
    assert [(r["id"], r["status"], r["tcg_price"]) for r in rows] == [
        (1, "owned", "2.5"), (2, "sold", "2.5")]


def test_the_boxes_route_searches_as_list_boxes_does(world):  # noqa: F811
    shoebox = world.ok("create_box", name="Shoebox", description="bulk commons")["box"]["id"]
    world.ok("create_box", name="Tin")

    def ids(url):
        return [b["id"] for b in world.api("GET", url)]

    assert ids("/api/boxes?q=%22bulk+commons%22") == [shoebox]
    searched = world.ok("list_boxes", q='"bulk commons"')["boxes"]
    assert [b["id"] for b in searched] == [shoebox]
    assert len(ids("/api/boxes")) == 2
