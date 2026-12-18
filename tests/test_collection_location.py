"""/api/collection says where a row's copies are and what state they are in, and sorts by both.

A grouped row counts several copies, so it names a holder only when every copy
has the same one; otherwise it says "mixed", which is not the same answer as
"unassigned".

To run: uv run pytest tests/test_collection_location.py -v
"""

import pytest
from starlette.testclient import TestClient

from mtg_collector.asgi_app import create_app
from mtg_collector.db.connection import open_connection
from mtg_collector.db.models import (
    Binder,
    BinderRepository,
    Box,
    BoxRepository,
    CollectionEntry,
    CollectionRepository,
    CubeRepository,
    Deck,
    DeckRepository,
    Order,
    OrderRepository,
)


@pytest.fixture
def world(fixture_copy, tmp_path):
    """One printing per situation, each with its own copies."""
    conn = open_connection(str(fixture_copy))
    ids = [r[0] for r in conn.execute(
        "SELECT printing_id FROM printings WHERE finishes LIKE '%nonfoil%' "
        "AND printing_id NOT IN (SELECT printing_id FROM collection) "
        "ORDER BY printing_id LIMIT 12")]
    names = ("in_deck", "in_cube", "in_binder", "two_binders", "half_binder",
             "free", "ordered", "received", "in_box", "binder_and_box",
             "bought_apart", "in_two_mails")
    p = dict(zip(names, ids))
    collection = CollectionRepository(conn)
    binders, decks = BinderRepository(conn), DeckRepository(conn)

    def own(name, **extra):
        return collection.add(CollectionEntry(
            id=None, printing_id=p[name], finish="nonfoil", source="test", **extra))

    alpha = binders.add(Binder(id=None, name="alpha binder"))
    zulu = binders.add(Binder(id=None, name="Zulu binder"))
    deck = decks.add(Deck(id=None, name="Mono Deck"))
    cube = CubeRepository(conn).add({"name": "Keeper Cube"})
    order = OrderRepository(conn).add(
        Order(id=None, order_number="A-1", seller_name="Card Shop"))
    other = OrderRepository(conn).add(
        Order(id=None, order_number="B-2", seller_name="Other Shop"))

    decks.add_cards(deck, [own("in_deck")])
    CubeRepository(conn).hold_copies(cube, [own("in_cube")])
    binders.add_cards(alpha, [own("in_binder"), own("in_binder")])
    binders.add_cards(alpha, [own("two_binders")])
    binders.add_cards(zulu, [own("two_binders")])
    binders.add_cards(zulu, [own("half_binder")])
    own("half_binder")
    own("free")
    own("ordered", status="ordered", order_id=order)
    own("received", order_id=order)
    boxes = BoxRepository(conn)
    shoebox = boxes.add(Box(id=None, name="Shoebox"))
    boxes.add_cards(shoebox, [own("in_box", order_id=order), own("binder_and_box")])
    binders.add_cards(alpha, [own("binder_and_box")])
    own("bought_apart", order_id=order, purchase_price=1.0)
    own("bought_apart", order_id=other, purchase_price=2.0)
    own("bought_apart")
    own("in_two_mails", status="ordered", order_id=order)
    own("in_two_mails", status="ordered", order_id=other)
    conn.commit()
    conn.close()

    static = tmp_path / "static"
    static.mkdir()
    client = TestClient(create_app(None, static, str(fixture_copy)),
                        raise_server_exceptions=False)
    return {"client": client, "p": p, "alpha": alpha, "zulu": zulu, "deck": deck,
            "cube": cube, "order": order, "other": other, "box": shoebox, "db": fixture_copy}


def _get(world, **params):
    r = world["client"].get("/api/collection", params={"limit": 1000, **params})
    assert r.status_code == 200, r.text
    return r.json()


def _rows(world, **params):
    return {row["printing_id"]: row for row in _get(world, **params)["rows"]
            if row["printing_id"] in world["p"].values()}


def _location(world, name, **params):
    return _rows(world, **params)[world["p"][name]]["location"]


def test_a_row_names_the_container_or_order_that_holds_its_copies(world):
    assert _location(world, "in_deck") == {"kind": "deck", "id": world["deck"], "name": "Mono Deck"}
    assert _location(world, "in_cube") == {"kind": "cube", "id": world["cube"], "name": "Keeper Cube"}
    assert _location(world, "in_binder") == {
        "kind": "binder", "id": world["alpha"], "name": "alpha binder"}
    assert _location(world, "in_box") == {"kind": "box", "id": world["box"], "name": "Shoebox"}
    assert _location(world, "ordered") == {
        "kind": "order", "id": world["order"], "name": "Card Shop #A-1"}
    assert _location(world, "free") == {"kind": "unassigned", "id": None, "name": "Unassigned"}


def test_a_boxed_copy_is_named_by_its_box_on_each_copy_row(world):
    rows = _get(world, sort="location", expand="copies")["rows"]
    held = [r["location"] for r in rows if r["printing_id"] == world["p"]["in_box"]]

    assert held == [{"kind": "box", "id": world["box"], "name": "Shoebox"}]


def test_an_order_no_longer_holds_a_copy_that_has_arrived(world):
    assert _location(world, "received")["kind"] == "unassigned"


def test_copies_from_different_orders_are_one_row_that_names_no_order(world):
    rows = [r for r in _get(world)["rows"] if r["printing_id"] == world["p"]["bought_apart"]]

    assert [r["qty"] for r in rows] == [3]
    assert not {"order_id", "order_seller", "order_number", "order_date",
                "purchase_price"} & rows[0].keys()


def test_copies_in_the_mail_on_two_orders_are_one_row_with_a_place_per_order(world):
    assert _location(world, "in_two_mails")["places"] == [
        {"kind": "order", "id": world["order"], "name": "Card Shop #A-1", "count": 1},
        {"kind": "order", "id": world["other"], "name": "Other Shop #B-2", "count": 1},
    ]


def test_a_row_whose_copies_share_one_order_carries_it(world):
    row = _rows(world)[world["p"]["ordered"]]

    assert (row["order_id"], row["order_seller"], row["order_number"]) == (
        world["order"], "Card Shop", "A-1")


@pytest.mark.parametrize("name", ["two_binders", "half_binder", "binder_and_box"])
def test_copies_in_different_places_read_mixed_not_as_either_one(world, name):
    def binder(key, label):
        return {"kind": "binder", "id": world[key], "name": label, "count": 1}

    alpha, zulu = binder("alpha", "alpha binder"), binder("zulu", "Zulu binder")
    places = {
        "two_binders": [alpha, zulu],
        "half_binder": [
            {"kind": "unassigned", "id": None, "name": "Unassigned", "count": 1}, zulu],
        "binder_and_box": [
            alpha, {"kind": "box", "id": world["box"], "name": "Shoebox", "count": 1}],
    }

    assert _location(world, name) == {
        "kind": "mixed", "id": None, "name": "mixed", "places": places[name]}


@pytest.mark.parametrize("params", [
    {"q": "binder:alpha"},
    {"cards": "{link}"},
    {"cards": "{link}", "q": "binder:alpha"},
], ids=["filtered", "shared-link", "filtered-shared-link"])
def test_places_count_the_copies_the_row_counts(world, params):
    """A filter that drops copies from a row drops them from its places too."""
    link = _link(world, "two_binders")
    row = _rows(world, **{k: v.replace("{link}", link) for k, v in params.items()}
                )[world["p"]["two_binders"]]
    places = row["location"].get("places", [{**row["location"], "count": row["qty"]}])

    assert sum(p["count"] for p in places) == row["qty"]
    assert [p["name"] for p in places] == (
        ["alpha binder"] if "q" in params else ["alpha binder", "Zulu binder"])


def _spread(world, *copies):
    """Add (binder name or None, CollectionEntry fields) copies of one unowned printing."""
    conn = open_connection(str(world["db"]))
    (printing,) = conn.execute(
        "SELECT printing_id FROM printings WHERE finishes LIKE '%nonfoil%' "
        "AND printing_id NOT IN (SELECT printing_id FROM collection) "
        "ORDER BY printing_id LIMIT 1").fetchone()
    collection, binders = CollectionRepository(conn), BinderRepository(conn)
    held = {"alpha": world["alpha"], "zulu": world["zulu"]}
    for binder, extra in copies:
        copy = collection.add(CollectionEntry(
            id=None, printing_id=printing, finish="nonfoil", source="test", **extra))
        if binder:
            binders.add_cards(held[binder], [copy])
    conn.commit()
    link = conn.execute(
        "SELECT set_code || ':' || collector_number FROM printings WHERE printing_id = ?",
        (printing,)).fetchone()[0]
    conn.close()
    return printing, link


def _counts(row):
    return [(p["name"], p["count"]) for p in row["location"].get("places", [])]


@pytest.mark.parametrize("shared_link", [False, True], ids=["owned", "shared-link"])
def test_a_filter_drops_its_copies_from_a_row_that_stays_mixed(world, shared_link):
    new, old = {"acquired_at": "2024-05-01"}, {"acquired_at": "2001-05-01"}
    printing, link = _spread(
        world, ("alpha", new), ("alpha", new), ("zulu", old), (None, new))
    params = {"q": "added>2010", **({"cards": link} if shared_link else {})}

    (row,) = [r for r in _get(world, **params)["rows"] if r["printing_id"] == printing]

    assert row["qty"] == 3
    assert _counts(row) == [("alpha binder", 2), ("Unassigned", 1)]


def test_each_row_of_one_printing_counts_only_its_own_copies(world):
    near, played = {"condition": "Near Mint"}, {"condition": "Lightly Played"}
    printing, _ = _spread(
        world,
        ("alpha", near), ("zulu", near),
        ("zulu", played), ("zulu", played), (None, played),
        ("alpha", {"condition": "Damaged"}))

    rows = {r["condition"]: r for r in _get(world)["rows"] if r["printing_id"] == printing}

    assert {c: (r["qty"], _counts(r)) for c, r in rows.items()} == {
        "Near Mint": (2, [("alpha binder", 1), ("Zulu binder", 1)]),
        "Lightly Played": (3, [("Zulu binder", 2), ("Unassigned", 1)]),
        "Damaged": (1, []),
    }


def test_a_row_of_copies_in_different_states_reads_mixed(world):
    """The default rows are split by status; a shared link's row is per printing."""
    client = world["client"]
    added = client.post("/api/collection", json={
        "printing_id": world["p"]["free"], "finish": "nonfoil",
        "acquired_at": "2025-01-01"}).json()
    disposed = client.post(
        f"/api/collection/{added['id']}/dispose", json={"new_status": "listed"})
    assert disposed.status_code == 200, disposed.text

    row = _rows(world, cards=_link(world, "free"))[world["p"]["free"]]

    assert (row["status"], row["qty"]) == ("mixed", 2)


def _link(world, name):
    """The `cards=` shared-link form of one of the world's printings."""
    row = _rows(world)[world["p"][name]]
    return f"{row['set_code']}:{row['collector_number']}"


def test_a_shared_link_narrowed_by_a_query_still_finds_its_cards(world):
    rows = _rows(world, cards=_link(world, "two_binders"), q="binder:alpha")

    assert rows[world["p"]["two_binders"]]["qty"] == 1


def test_a_card_nobody_owns_has_no_location(world):
    rows = _get(world, q="is:unowned", limit=50)["rows"]
    unowned = [r for r in rows if r["qty"] == 0]
    assert unowned
    assert all(r["location"] is None and r["status"] is None for r in unowned)


@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_sorting_by_location_orders_the_whole_result_by_holder_name(world, direction):
    rows = _get(world, sort="location", order=direction)["rows"]
    names = [r["location"]["name"].casefold() for r in rows]

    assert names == sorted(names, reverse=direction == "desc")
    assert {"alpha binder", "mixed", "mono deck", "zulu binder"} & set(names)
    by_name = [r["printing_id"] for r in _get(world, sort="name", order=direction)["rows"]]
    assert [r["printing_id"] for r in rows] != by_name


def test_sorting_by_status_orders_the_whole_result_by_status(world):
    rows = _get(world, sort="status")["rows"]
    statuses = [r["status"] for r in rows]

    assert statuses == sorted(statuses)
    assert statuses[0] == "ordered"


@pytest.mark.parametrize("params", [
    {"sort": "location"},
    {"sort": "location", "order": "desc"},
    {"sort": "status"},
    {"sort": "location", "expand": "copies"},
    {"sort": "location", "cards": "{link}"},
], ids=["location", "location-desc", "status", "copies", "unowned"])
def test_a_cursor_walk_of_the_new_sorts_is_the_unpaged_order(world, params):
    links = ",".join(_link(world, name) for name in world["p"])
    params = {k: v.replace("{link}", links) for k, v in params.items()}

    def identity(r):
        return (r["printing_id"], r.get("finish"), r.get("status"), r.get("collection_id"))

    whole = [identity(r) for r in _get(world, **params)["rows"]]
    walked, cursor = [], None
    while True:
        body = _get(world, **params, limit=3, **({"cursor": cursor} if cursor else {}))
        walked.extend(identity(r) for r in body["rows"])
        cursor = body["next_cursor"]
        if not cursor:
            break

    assert walked == whole
