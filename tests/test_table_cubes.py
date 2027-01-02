"""``/api/play/cubes``: what the virtual table drafts from.

Who may read the addresses is ``tests/test_table_decks.py``'s.

To run: uv run pytest tests/test_table_cubes.py -v
"""

import json
import sqlite3
from contextlib import closing

import pytest

from mtg_collector.services.table_cubes import table_cube
from tests.direct_call import request
from tests.test_deck_status_filter import World
from tests.test_table_decks import _session, provider, site  # noqa: F401 (fixtures)

BACK = "https://img.test/back/dfc.jpg"


def _printing(world, pid, **facts):
    world.card(pid, **facts)
    world.run("UPDATE printings SET image_uri = ? WHERE printing_id = ?",
              f"https://img.test/front/{pid}.jpg", pid)
    return pid


@pytest.fixture
def world(tmp_path):
    w = World(str(tmp_path / "cube.sqlite"))
    w.run("INSERT INTO sets (set_code, set_name) VALUES ('oth', 'Other Set')")
    _printing(w, "bear", name="Bear", finishes=("nonfoil", "foil"))
    _printing(w, "dfc", name="Day // Night")
    w.run("UPDATE printings SET layout = 'transform', raw_json = ? WHERE printing_id = 'dfc'",
          json.dumps({"card_faces": [{}, {"image_uris": {"normal": BACK}}]}))
    _printing(w, "elf", name="Elf", oracle="o-elf")
    _printing(w, "elf-old", name="Elf", oracle="o-elf")
    w.run("UPDATE printings SET set_code = 'oth', rarity = 'rare' WHERE printing_id = 'elf-old'")
    return w


def _cube(world, cube_id, name="Cube", loose=(), packs=()):
    """A cube holding ``loose`` copies and owning ``packs`` of (deck id, copies)."""
    world.run("INSERT INTO cubes (id, name, created_at, updated_at) VALUES (?, ?, 'now', 'now')",
              cube_id, name)
    for copy_id in loose:
        world.run("INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, ?)", copy_id, cube_id)
    for deck_id, copies in packs:
        world.run("INSERT INTO decks (id, name, description, state_id, created_at, updated_at) "
                  "VALUES (?, ?, 'twenty cards', 1, 'now', 'now')", deck_id, f"Pack {deck_id}")
        world.repo(lambda repo: repo.add_cards(deck_id, copies))
        world.run("INSERT INTO cube_packs (cube_id, deck_id) VALUES (?, ?)", cube_id, deck_id)


def _rule(world, cube_id, common=1, rare=3):
    world.run("UPDATE cubes SET rule_set_code = 'tst', rule_no_basics = 1, rule_common = ?, "
              "rule_uncommon = 1, rule_rare = ?, rule_mythic = 1 WHERE id = ?",
              common, rare, cube_id)


def _read(world, cube_id):
    status, cube = request(world.path, "GET", f"/api/play/cubes/{cube_id}")
    assert status == 200, cube
    return cube


def _dealt(cards):
    return [(c["printing"], c["finish"], c["count"], c["deal"]) for c in cards]


def test_the_listing_counts_packs_and_loose_owned_copies_by_name(world):
    _cube(world, 1, "packed", packs=[(1, world.own("bear", n=2)), (2, world.own("elf"))])
    _cube(world, 2, "Loose", loose=world.own("bear", n=3))
    ordered = world.own("elf", n=2)
    world.run("UPDATE collection SET status = 'ordered' WHERE id = ?", ordered[0])
    _cube(world, 3, "both", loose=ordered, packs=[(3, world.own("dfc"))])
    _cube(world, 4, "Empty")

    assert request(world.path, "GET", "/api/play/cubes") == (200, [
        {"id": 3, "name": "both", "packs": 1, "cards": 1},
        {"id": 4, "name": "Empty", "packs": 0, "cards": 0},
        {"id": 2, "name": "Loose", "packs": 0, "cards": 3},
        {"id": 1, "name": "packed", "packs": 2, "cards": 0}])


def test_a_card_is_everything_the_table_is_told_and_no_more(world):
    _cube(world, 1, loose=world.own("dfc", n=2), packs=[(7, world.own("bear"))])
    _rule(world, 1)

    assert _read(world, 1) == {
        "id": 1, "name": "Cube", "order": "name",
        "packs": [{"id": 7, "name": "Pack 7", "description": "twenty cards", "cards": [{
            "printing": "bear", "finish": "nonfoil", "count": 1, "deal": 1, "name": "Bear",
            "set": "TST", "number": "1", "rarity": "common", "type": "Creature — Goblin",
            "cost": "{R}", "value": 1, "colors": ["R"],
            "picture": "https://img.test/front/bear.jpg", "back": None}]}],
        "cards": [{
            "printing": "dfc", "finish": "nonfoil", "count": 2, "deal": 1, "name": "Day // Night",
            "set": "TST", "number": "2", "rarity": "common", "type": "Creature — Goblin",
            "cost": "{R}", "value": 1, "colors": ["R"],
            "picture": "https://img.test/front/dfc.jpg", "back": BACK}]}


def test_an_empty_cube_and_no_cube(world):
    _cube(world, 1)

    assert _read(world, 1) == {"id": 1, "name": "Cube", "order": "name", "packs": [], "cards": []}
    assert request(world.path, "GET", "/api/play/cubes/2")[0] == 404


def test_only_owned_copies_are_listed_in_packs_or_out(world):
    loose, packed = world.own("bear", n=3), world.own("elf", n=2)
    wanted = world.own("dfc")
    _cube(world, 1, loose=loose + wanted, packs=[(1, packed)])
    for copy_id, status in ((loose[0], "ordered"), (loose[1], "listed"),
                            (wanted[0], "ordered"), (packed[0], "ordered")):
        world.run("UPDATE collection SET status = ? WHERE id = ?", status, copy_id)
    world.run("INSERT INTO cube_lines (cube_id, oracle_id, qty) VALUES (1, 'o-elf', 4)")

    cube = _read(world, 1)

    assert _dealt(cube["cards"]) == [("bear", "nonfoil", 1, 1)]
    assert _dealt(cube["packs"][0]["cards"]) == [("elf", "nonfoil", 1, 1)]


@pytest.mark.parametrize("rule, foil, nonfoil", [(False, 1, 2), (True, 1, 0)],
                         ids=["no rule", "rule of one"])
def test_a_foil_and_a_nonfoil_are_two_entries_of_one_card(world, rule, foil, nonfoil):
    _cube(world, 1, loose=world.own("bear", n=2) + world.own("bear", finish="foil"))
    if rule:
        _rule(world, 1)

    assert _dealt(_read(world, 1)["cards"]) == [
        ("bear", "foil", 1, foil), ("bear", "nonfoil", 2, nonfoil)]


def test_two_printings_share_the_limit_of_the_rarity_in_the_rules_set(world):
    old, new = world.own("elf-old", n=2), world.own("elf", n=2)
    _cube(world, 1, loose=old + new)
    _rule(world, 1, common=3, rare=1)

    # elf-old is rare, but the rule's set printed it common: three between them.
    assert _dealt(_read(world, 1)["cards"]) == [
        ("elf-old", "nonfoil", 2, 2), ("elf", "nonfoil", 2, 1)]

    world.run("DELETE FROM cube_copies WHERE collection_id IN (?, ?)", *new)
    assert _dealt(_read(world, 1)["cards"]) == [("elf-old", "nonfoil", 2, 1)]


def test_a_packs_copies_use_none_of_the_limit(world):
    _cube(world, 1, loose=world.own("bear", n=2), packs=[(1, world.own("bear", n=2))])
    _rule(world, 1)

    cube = _read(world, 1)

    assert _dealt(cube["cards"]) == [("bear", "nonfoil", 2, 1)]
    assert _dealt(cube["packs"][0]["cards"]) == [("bear", "nonfoil", 2, 2)]


def test_a_rarity_the_rule_has_no_number_for_is_dealt_as_held(world):
    world.run("UPDATE printings SET rarity = 'special' WHERE printing_id = 'bear'")
    _cube(world, 1, loose=world.own("bear", n=2))
    _rule(world, 1)

    assert _dealt(_read(world, 1)["cards"]) == [("bear", "nonfoil", 2, 2)]


def test_450_cards_take_the_queries_one_card_takes(world):
    def copies(first, last):
        made = []
        for n in range(first, last):
            world.card(f"c{n}")
            made += world.own(f"c{n}")
        return made

    _cube(world, 1, "one", loose=copies(0, 1), packs=[(1, copies(1, 2))])
    _cube(world, 2, "many", loose=copies(2, 227),
          packs=[(deck, copies(227 + 45 * i, 272 + 45 * i)) for i, deck in enumerate(range(2, 7))])
    _rule(world, 1)
    _rule(world, 2)

    def queries(cube_id):
        statements = []
        with closing(sqlite3.connect(world.path)) as conn:
            conn.row_factory = sqlite3.Row
            conn.set_trace_callback(statements.append)
            cube = table_cube(conn, cube_id)
        return len(statements), len(cube["cards"]) + sum(len(p["cards"]) for p in cube["packs"])

    one, many = queries(1), queries(2)
    assert (one[1], many[1]) == (2, 450)
    assert one[0] == many[0]


def test_another_persons_cube_is_a_404(site, provider):  # noqa: F811
    _, me = _session(site, provider)
    _, other = _session(site, provider, email="b@x.org", sub="u2", code="c2")
    _cube(site.world, 1)

    assert site.get("/api/play/cubes/1", headers=me).status_code == 200
    assert site.get("/api/play/cubes/1", headers=other).status_code == 404
    assert site.get("/api/play/cubes", headers=other).json() == []
