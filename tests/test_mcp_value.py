"""The value tools on /mcp: the number a page shows, asked for by an agent (sp-1b9yo8).

To run: uv run pytest tests/test_mcp_value.py -v
"""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import pytest

from mtg_collector.db.connection import open_connection
from tests import mcp_world
from tests.mcp_world import INVALID_PARAMS, provider, template, world  # noqa: F401  (fixtures)
from tests.stored_series import write_series
from tests.test_container_value import seed_containers

EXPECTED_TOOLS = {
    "get_value", "get_value_history", "get_set_values", "get_price_history",
}

#: Where the pages read each container's total.
ROUTES = {"deck": "/api/decks/{}", "cube": "/api/cubes/{}",
          "binder": "/api/binders/{}", "deck_group": "/api/deck-groups/{}"}


@pytest.fixture
def seeded(world):
    """alice with a deck, a cube, a binder and a deck group of priced copies."""
    names, _ = seed_containers(world.db)
    return world, {"deck": names["deck"], "cube": names["cube"],
                   "binder": names["binder"], "deck_group": names["group"]}


# The sold copy in the binder is no part of any total or count.
@pytest.mark.parametrize("scope,copies", [
    ("deck", 2), ("cube", 2), ("binder", 1), ("deck_group", 2)])
def test_get_value_totals_a_container_as_its_page_does(seeded, scope, copies):
    world, ids = seeded
    shown = world.api("GET", ROUTES[scope].format(ids[scope]))["total_value"]

    assert shown > 0
    assert world.ok("get_value", scope=scope, id=ids[scope]) == {
        "scope": scope, "id": ids[scope], "total_value": shown, "copy_count": copies}


def test_get_value_totals_the_collection_as_the_collection_page_does(seeded):
    world, _ = seeded
    shown = world.api("GET", "/api/collection")["total_value"]

    # The fixture's four copies and the five seeded ones not sold.
    assert world.ok("get_value", scope="collection") == {
        "scope": "collection", "total_value": shown, "copy_count": 9}


def test_collection_summary_totals_the_value_get_value_does(seeded):
    world, _ = seeded

    assert (world.ok("collection_summary")["total_value"]
            == world.ok("get_value", scope="collection")["total_value"])


def test_get_value_of_an_empty_collection_is_zero(seeded):
    world, _ = seeded

    assert world.ok("get_value", who="bobby", scope="collection") == {
        "scope": "collection", "total_value": 0, "copy_count": 0}


@pytest.mark.parametrize("scope,noun", [
    ("deck", "deck"), ("cube", "cube"), ("binder", "binder"), ("deck_group", "deck group")])
def test_get_value_refuses_a_container_the_caller_does_not_have(seeded, scope, noun):
    world, ids = seeded

    assert world.refused("get_value", who="bobby", scope=scope, id=ids[scope]) == (
        f"not found: {noun} {ids[scope]}")


@pytest.mark.parametrize("arguments", [
    {"scope": "deck"}, {"scope": "collection", "id": 1}, {"scope": "shoe", "id": 1}, {}])
def test_get_value_takes_an_id_for_a_container_and_none_for_the_collection(world, arguments):
    error = world.rpc("tools/call", {"name": "get_value", "arguments": arguments})["error"]

    assert error["code"] == INVALID_PARAMS
    assert error["message"].startswith("invalid arguments for get_value")


def _write_series(db):
    conn = open_connection(str(db))
    try:
        write_series(conn)
    finally:
        conn.close()


def _two_sets(world):
    return [code for (code,) in mcp_world.query(
        world.db,
        "SELECT p.set_code FROM printings p JOIN latest_prices lp USING (set_code, collector_number)"
        " GROUP BY p.set_code ORDER BY COUNT(*), p.set_code LIMIT 2")]


@pytest.mark.parametrize("pricing", [{}, {"source": "cardkingdom", "price_type": "foil"}])
def test_get_set_values_returns_what_the_set_value_page_reads(world, pricing):
    sets = _two_sets(world)
    page = world.api("POST", "/api/set-value-data", json={"sets": sets, **pricing})

    assert {c["set_code"] for c in page} == set(sets)
    assert all("image_uri" in c for c in page)  # what a hovered row of the page shows
    assert world.ok("get_set_values", sets=sets, **pricing) == {"cards": page}


def test_get_value_history_returns_the_recorded_points(world):
    _write_series(world.db)
    # Figures no computation would give, so only the record can have answered.
    mcp_world.execute(world.db, "UPDATE collection_value_history"
                                " SET tcg_cents = 12345, ck_cents = 678")
    recorded = mcp_world.query(
        world.db, "SELECT d, n FROM collection_value_history ORDER BY d")

    history = world.ok("get_value_history")

    assert history["dates"] == [d for d, _ in recorded]
    assert history["counts"] == [n for _, n in recorded]
    assert history["tcg_values"] == [123.45] * len(recorded)
    assert history["ck_values"] == [6.78] * len(recorded)
    assert history == world.api("GET", "/api/collection/growth")


def test_get_value_history_takes_the_charts_window(seeded):
    world, _ = seeded  # copies acquired in 2025, so the history is long
    _write_series(world.db)
    page = world.api("GET", "/api/collection/growth?range=7")

    assert len(page["dates"]) == 8
    assert world.ok("get_value_history", range=7) == page


def test_get_value_totals_a_box_as_its_page_does(seeded):
    world, _ = seeded
    box = world.api("POST", "/api/boxes", json={"name": "Bulk"})["id"]
    loose = [i for (i,) in mcp_world.query(
        world.db,
        "SELECT id FROM collection WHERE status = 'owned' AND binder_id IS NULL"
        " AND id NOT IN (SELECT collection_id FROM deck_cards)"
        " AND id NOT IN (SELECT collection_id FROM cube_copies) ORDER BY id")]
    world.api("POST", f"/api/boxes/{box}/cards", json={"collection_ids": loose})
    shown = world.api("GET", f"/api/boxes/{box}")["total_value"]

    assert shown > 0
    assert world.ok("get_value", scope="box", id=box) == {
        "scope": "box", "id": box, "total_value": shown, "copy_count": len(loose)}


def test_get_price_history_is_what_the_page_reads(world):
    ((set_code, number),) = mcp_world.query(
        world.db, "SELECT set_code, collector_number FROM printings WHERE printing_id = ?",
        (world.one["printing_id"],))
    for price, day in ((1.0, "2031-01-01"), (2.0, "2031-01-02")):
        mcp_world.execute(
            world.db, "INSERT INTO prices (set_code, collector_number, source, price_type, "
                      "price, observed_at) VALUES (?, ?, 'tcgplayer', 'normal', ?, ?)",
            (set_code, number, price, day))
    history = world.ok("get_price_history", set=set_code.upper(), collector_number=number)
    assert history == world.api("GET", f"/api/price-history/{set_code}/{number}")
    assert history["tcgplayer_normal"][-1] == {"date": "2031-01-02", "price": 2.0}
    assert world.ok("get_price_history", set="zzz", collector_number="1") == {}
