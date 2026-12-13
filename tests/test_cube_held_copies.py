"""A copy a cube holds is named as held by it, and the search query can narrow to such copies.

To run: uv run pytest tests/test_cube_held_copies.py -v
"""

import pytest
from starlette.testclient import TestClient

from mtg_collector.asgi_app import create_app
from mtg_collector.db.connection import open_connection
from mtg_collector.db.models import (
    CollectionEntry,
    CollectionRepository,
    CubeRepository,
)


@pytest.fixture
def world(fixture_copy, tmp_path):
    """Two cubes, one holding two copies of a printing and the other one copy of
    another; a third printing has a held and a free copy in one collection row."""
    conn = open_connection(str(fixture_copy))
    ids = [r[0] for r in conn.execute(
        "SELECT printing_id FROM printings WHERE finishes LIKE '%nonfoil%' "
        "AND printing_id NOT IN (SELECT printing_id FROM collection) "
        "ORDER BY printing_id LIMIT 4")]
    collection, cubes = CollectionRepository(conn), CubeRepository(conn)

    def own(printing_id):
        return collection.add(CollectionEntry(
            id=None, printing_id=printing_id, finish="nonfoil", source="test"))

    keeper = cubes.add({"name": "Keeper"})
    other = cubes.add({"name": "Other"})
    pair, solo, mixed, free = ids
    held_pair = [own(pair), own(pair)]
    held_solo = own(solo)
    held_mixed, loose_mixed = own(mixed), own(mixed)
    loose = own(free)
    cubes.hold_copies(keeper, [*held_pair, held_mixed])
    cubes.hold_copies(other, [held_solo])
    conn.commit()
    conn.close()

    static = tmp_path / "static"
    static.mkdir()
    client = TestClient(create_app(None, static, str(fixture_copy)),
                        raise_server_exceptions=False)
    return {
        "client": client, "db": fixture_copy, "keeper": keeper, "other": other,
        "pair": pair, "solo": solo, "mixed": mixed, "free": free,
        "held_pair": held_pair, "held_solo": held_solo,
        "held_mixed": held_mixed, "loose_mixed": loose_mixed, "loose": loose,
    }


def _rows(world, query="", **params):
    r = world["client"].get("/api/collection", params={"q": query, "limit": 1000, **params})
    assert r.status_code == 200, r.text
    return r.json()


def _by_printing(world, **params):
    return {row["printing_id"]: row for row in _rows(world, **params)["rows"]
            if row["printing_id"] in (world["pair"], world["solo"], world["mixed"], world["free"])}


def test_a_collection_row_names_the_cube_that_holds_all_its_copies(world):
    rows = _by_printing(world)

    assert (rows[world["pair"]]["cube_id"], rows[world["pair"]]["cube_name"]) == (
        world["keeper"], "Keeper")
    assert rows[world["solo"]]["cube_name"] == "Other"
    assert "cube_id" not in rows[world["free"]]
    # One copy of the row is free, so the row is not the cube's.
    assert "cube_id" not in rows[world["mixed"]]


def test_a_row_split_between_two_cubes_names_neither(world):
    conn = open_connection(str(world["db"]))
    CubeRepository(conn).hold_copies(world["other"], [world["loose_mixed"]])
    conn.commit()
    conn.close()

    row = _by_printing(world)[world["mixed"]]

    assert row["qty"] == 2 and "cube_id" not in row


def test_each_row_of_the_per_copy_listing_names_its_own_cube(world):
    rows = {r["collection_id"]: r for r in _rows(world, expand="copies")["rows"]}

    assert rows[world["held_mixed"]]["cube_name"] == "Keeper"
    assert "cube_id" not in rows[world["loose_mixed"]]


def test_card_detail_copies_name_the_cube_that_holds_them(world):
    r = world["client"].get("/api/collection/copies", params={"printing_id": world["mixed"]})

    copies = {c["id"]: c for c in r.json()}
    assert (copies[world["held_mixed"]]["cube_id"], copies[world["held_mixed"]]["cube_name"]) == (
        world["keeper"], "Keeper")
    assert copies[world["loose_mixed"]]["cube_id"] is None


@pytest.mark.parametrize("expand", ["", "copies"])
@pytest.mark.parametrize("term", ["is:cubed", "cube:*"])
def test_the_cubed_terms_keep_only_cube_held_copies(world, expand, term):
    params = {"expand": expand} if expand else {}
    everything = _rows(world, **params)

    held = _rows(world, term, **params)

    all_held = [*world["held_pair"], world["held_solo"], world["held_mixed"]]
    assert held["total_qty"] == len(all_held) < everything["total_qty"]
    if expand:
        assert sorted(r["collection_id"] for r in held["rows"]) == sorted(all_held)
    else:
        assert {r["printing_id"]: r["qty"] for r in held["rows"]} == {
            world["pair"]: 2, world["solo"]: 1, world["mixed"]: 1}


def _copy_ids(world, query):
    return sorted(r["collection_id"] for r in _rows(world, query, expand="copies")["rows"])


@pytest.mark.parametrize("term", [
    "cube:{other}", "cube={other}", "cube:oth", "cube=other", 'cube:"Other"',
])
def test_a_cube_term_keeps_only_that_cubes_copies(world, term):
    assert _copy_ids(world, term.format(**world)) == [world["held_solo"]]


def test_an_exact_cube_name_term_does_not_match_a_part_of_it(world):
    assert _copy_ids(world, "cube=oth") == []


@pytest.mark.parametrize("term", ["-is:cubed", "not:cubed", "cube!=*"])
def test_the_negated_cube_terms_leave_out_every_held_copy(world, term):
    ids = _copy_ids(world, term)

    assert world["loose"] in ids and world["loose_mixed"] in ids
    assert not set(ids) & {*world["held_pair"], world["held_solo"], world["held_mixed"]}


def test_a_negated_cube_name_leaves_out_only_that_cubes_copies(world):
    ids = _copy_ids(world, "cube!=Other")

    assert world["held_solo"] not in ids
    assert world["held_mixed"] in ids and world["loose"] in ids


def test_the_growth_chart_follows_a_cube_term(world):
    r = world["client"].get("/api/collection/growth", params={"q": f"cube:{world['keeper']}"})

    assert r.status_code == 200
    assert r.json()["counts"][-1] == 3


def _add_cube(world, name):
    conn = open_connection(str(world["db"]))
    cube_id = CubeRepository(conn).add({"name": name})
    conn.commit()
    conn.close()
    return cube_id


def test_cube_suggestions_are_values_the_term_resolves_to_that_cube(world):
    spaced = _add_cube(world, "Keeper Two")
    numbered = _add_cube(world, "2024")

    def suggested(prefix):
        r = world["client"].get("/api/search-suggest", params={"key": "cube", "prefix": prefix})
        return [(s["label"], s["value"]) for s in r.json()]

    assert suggested("keep") == [("Keeper", "Keeper"), ("Keeper Two", '"Keeper Two"')]
    # A bare number in a cube term is an id, so a numbered cube is offered by its id.
    assert suggested("202") == [("2024", str(numbered))]
    assert spaced != numbered


@pytest.mark.parametrize("term", ["cube:\u00b2", "cube:99999999999999999999"])
def test_a_cube_term_that_is_no_usable_number_matches_nothing(world, term):
    assert _copy_ids(world, term) == []
