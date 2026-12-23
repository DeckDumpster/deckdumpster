"""The cube tools on /mcp."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import json
import sqlite3

import pytest

from tests import mcp_world
from tests.mcp_world import (  # noqa: F401 (fixtures)
    _exists,
    _line,
    _oracle,
    _order_line,
    _page,
    _status,
    provider,
    template,
    world,
)

EXPECTED_TOOLS = {
    "list_cubes", "get_cube", "create_cube", "update_cube", "delete_cube", "set_cube_list",
    "set_cube_line", "build_cube_list", "hold_cube_copies", "release_cube_copies",
    "swap_cube_copies", "add_cube_packs", "remove_cube_packs",
}


CUBE_SET = (  # oracle_id, name, type_line, rarity
    ("cu-c", "Cube Common", "Creature", "common"),
    ("cu-u", "Cube Uncommon", "Instant", "uncommon"),
    ("cu-r", "Cube Rare", "Sorcery", "rare"),
    ("cu-m", "Cube Mythic", "Planeswalker", "mythic"),
    ("cu-b", "Cube Forest", "Basic Land — Forest", "common"),
)


def _cube_set(world):
    """A set 'zcb' with one card per rarity and a basic land, and a printing of
    each card in another set so a preferred printing can be the wrong one."""
    execute = mcp_world.execute
    execute(world.db, "INSERT INTO sets (set_code, set_name) VALUES ('zcb', 'Cube Set')")
    for n, (oracle, name, type_line, rarity) in enumerate(CUBE_SET, 1):
        execute(world.db, "INSERT INTO cards (oracle_id, name, type_line) VALUES (?, ?, ?)",
                (oracle, name, type_line))
        execute(world.db,
                "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, "
                "rarity, finishes) VALUES (?, ?, 'zcb', ?, ?, '[\"nonfoil\"]')",
                (f"zcb-{oracle}", oracle, str(n), rarity))


def _cube_lines(cube):
    return {ln["oracle_id"]: (ln["qty"], ln["printing_id"]) for ln in cube["lines"]}


def test_a_cube_is_listed_edited_cut_renamed_and_deleted_with_every_change_logged(world):
    cube_id = world.ok("create_cube", name="Mine", description="d")["cube"]["id"]
    assert world.ok("get_cube", id=cube_id)["cube"]["lines"] == []
    a, b, c = (world.two, world.one, world.other)
    listed = world.ok("set_cube_list", id=cube_id, lines=[
        {"oracle_id": x["oracle_id"], "qty": q, "printing_id": x["printing_id"]}
        for x, q in ((a, 2), (b, 1), (c, 1))])["cube"]
    assert _cube_lines(listed) == {
        a["oracle_id"]: (2, a["printing_id"]), b["oracle_id"]: (1, b["printing_id"]),
        c["oracle_id"]: (1, c["printing_id"])}
    assert {ln["name"] for ln in listed["lines"]} == {a["name"], b["name"], c["name"]}
    assert len(listed["changes"]) == 3
    world.ok("set_cube_line", id=cube_id, oracle_id=a["oracle_id"], qty=3)
    edited = world.ok("get_cube", id=cube_id)["cube"]
    assert _cube_lines(edited)[a["oracle_id"]] == (3, None)
    world.ok("set_cube_line", id=cube_id, oracle_id=b["oracle_id"], qty=0)
    cut = world.ok("get_cube", id=cube_id)["cube"]
    assert b["oracle_id"] not in _cube_lines(cut)
    change = cut["changes"][-1]
    assert (change["oracle_id"], change["qty_before"], change["qty_after"]) == (
        b["oracle_id"], 1, None)
    assert len(cut["changes"]) == 5
    assert (edited["changes"][-1]["qty_before"], edited["changes"][-1]["qty_after"],
            edited["changes"][-1]["printing_before"]) == (2, 3, a["printing_id"])
    renamed = world.ok("update_cube", id=cube_id, name="Ours")["cube"]
    assert (renamed["name"], renamed["description"]) == ("Ours", "d")
    assert [c["name"] for c in world.ok("list_cubes")["cubes"]] == ["Ours"]
    assert world.ok("delete_cube", id=cube_id, packs="detach") == {"deleted": cube_id}
    assert world.ok("list_cubes") == {"cubes": []}
    assert "not found" in world.refused("get_cube", id=cube_id)


def test_a_cubes_storage_location_is_set_read_and_cleared(world):
    made = world.ok("create_cube", name="Mine", storage_location="closet")["cube"]
    assert made["storage_location"] == "closet"
    moved = world.ok("update_cube", id=made["id"], storage_location="shelf 2")["cube"]
    assert moved["storage_location"] == "shelf 2"
    assert world.ok("get_cube", id=made["id"])["cube"]["storage_location"] == "shelf 2"
    assert [c["storage_location"] for c in world.ok("list_cubes")["cubes"]] == ["shelf 2"]
    renamed = world.ok("update_cube", id=made["id"], name="Ours")["cube"]
    assert renamed["storage_location"] == "shelf 2"
    for cleared in ("", None):
        world.ok("update_cube", id=made["id"], storage_location="shelf 2")
        out = world.ok("update_cube", id=made["id"], storage_location=cleared)["cube"]
        assert out["storage_location"] is None


def test_build_cube_list_writes_one_line_per_non_basic_card_at_its_rarity(world):
    _cube_set(world)
    cube_id = world.ok("create_cube", name="Zcb")["cube"]["id"]
    cube = world.ok("build_cube_list", id=cube_id, set_code="zcb", no_basics=True,
                    qty={"common": 2, "uncommon": 2, "rare": 1, "mythic": 1})["cube"]
    assert _cube_lines(cube) == {
        "cu-c": (2, "zcb-cu-c"), "cu-u": (2, "zcb-cu-u"),
        "cu-r": (1, "zcb-cu-r"), "cu-m": (1, "zcb-cu-m")}
    assert cube["source_rule"] == {
        "set_code": "zcb", "set_name": "Cube Set", "no_basics": True,
        "qty": {"common": 2, "uncommon": 2, "rare": 1, "mythic": 1}}
    assert len(cube["changes"]) == 4
    with_basics = world.ok("build_cube_list", id=cube_id, set_code="zcb", no_basics=False,
                           qty={"common": 1, "uncommon": 1, "rare": 1, "mythic": 1})["cube"]
    assert _cube_lines(with_basics)["cu-b"] == (1, "zcb-cu-b")
    assert len(with_basics["lines"]) == 5


def test_get_cube_carries_rules_text_each_held_copys_set_and_number_and_the_rule_set_name(world):
    execute = mcp_world.execute
    execute(world.db, "INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
    execute(world.db, "INSERT INTO sets (set_code, set_name) VALUES ('oth', 'Other Set')")
    faces = json.dumps({"card_faces": [{"oracle_text": "Front text"},
                                       {"oracle_text": "Back text"}]})
    for oracle, name, text in (("rt-1", "Plain", "Flying"),
                               ("rt-2", "Front // Back", "Front text")):
        execute(world.db, "INSERT INTO cards (oracle_id, name, type_line, oracle_text) "
                          "VALUES (?, ?, 'Instant', ?)", (oracle, name, text))
    for pid, oracle, code, cn, raw in (("tst-1", "rt-1", "tst", "1", None),
                                       ("tst-2", "rt-2", "tst", "2", faces),
                                       ("oth-1", "rt-1", "oth", "41", None)):
        execute(world.db,
                "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, "
                "rarity, finishes, raw_json) VALUES (?, ?, ?, ?, 'rare', '[\"nonfoil\"]', ?)",
                (pid, oracle, code, cn, raw))
    held = _new_copy(world, "oth-1")
    ordered = _new_copy(world, "oth-1", "ordered")
    extra = _new_copy(world, "oth-1")
    cube_id = world.ok("create_cube", name="Text")["cube"]["id"]
    world.ok("build_cube_list", id=cube_id, set_code="tst", no_basics=True,
             qty={"common": 1, "uncommon": 1, "rare": 2, "mythic": 1})
    world.ok("hold_cube_copies", id=cube_id, copy_ids=[held, ordered, extra])
    cube = world.ok("get_cube", id=cube_id)["cube"]
    assert _line(cube, "rt-1")["oracle_text"] == "Flying"
    assert _line(cube, "rt-2")["oracle_text"] == "Front text\n//\nBack text"
    assert [(c["copy_id"], c["oracle_text"]) for c in cube["not_on_list"]] == [(extra, "Flying")]
    for bucket, copy_id in (("held", held), ("held_on_order", ordered)):
        copy = _line(cube, "rt-1")[bucket][0]
        assert (copy["copy_id"], copy["set_code"], copy["collector_number"]) == (
            copy_id, "oth", "41")
    assert cube["source_rule"]["set_name"] == "Test Set"


def test_two_cubes_may_list_one_card_and_claim_no_copies(world):
    before = world.ok("collection_summary")
    for name in ("One", "Two"):
        cube_id = world.ok("create_cube", name=name)["cube"]["id"]
        world.ok("set_cube_line", id=cube_id, oracle_id=world.two["oracle_id"], qty=2)
    for cube in world.ok("list_cubes")["cubes"]:
        assert cube["card_count"] == 2
        assert world.ok("get_cube", id=cube["id"])["cube"]["lines"][0]["qty"] == 2
    assert world.ok("collection_summary") == before


def _cube_rows(world):
    return [mcp_world.query(world.db, f"SELECT * FROM {t} ORDER BY 1, 2")
            for t in ("cubes", "cube_lines", "cube_changes")]


@pytest.mark.parametrize("tool,arguments,message", [
    ("set_cube_list", {"lines": [{"oracle_id": "cu-c", "qty": 1, "printing_id": "zcb-cu-u"}]},
     "is not a printing of card 'cu-c'"),
    ("set_cube_list", {"lines": [{"oracle_id": "cu-c", "qty": 1},
                                 {"oracle_id": "nope", "qty": 1}]}, "unknown card 'nope'"),
    ("set_cube_list", {"lines": [{"oracle_id": "cu-c", "qty": 1},
                                 {"oracle_id": "cu-c", "qty": 2}]}, "appears twice"),
    ("set_cube_line", {"oracle_id": "cu-c", "qty": 1, "printing_id": "zcb-cu-u"},
     "is not a printing of card 'cu-c'"),
    ("set_cube_line", {"oracle_id": "nope", "qty": 1}, "unknown card 'nope'"),
    ("build_cube_list", {"set_code": "nope", "no_basics": True,
                         "qty": {"common": 1, "uncommon": 1, "rare": 1, "mythic": 1}},
     "unknown set 'nope'"),
    ("create_cube", {"name": "  "}, "name is required"),
    ("create_cube", {"name": "Existing"}, "cube 'Existing' already exists"),
    ("update_cube", {"id": 1, "name": "Other"}, "cube 'Other' already exists"),
    ("update_cube", {"id": 1, "name": ""}, "name is required"),
])
def test_a_refused_cube_call_changes_nothing(world, tool, arguments, message):
    _cube_set(world)
    first = world.ok("create_cube", name="Existing")["cube"]["id"]
    world.ok("create_cube", name="Other")
    world.ok("set_cube_line", id=first, oracle_id="cu-r", qty=1)
    before = _cube_rows(world)
    arguments = {"id": first, **arguments} if "id" not in arguments and tool not in (
        "create_cube",) else arguments
    assert message in world.refused(tool, **arguments)
    assert _cube_rows(world) == before


def _copy_ids(card):
    return sorted(card["copy_ids"])


def _free_rows(world, card):
    found = world.ok("search_cards", q="is:unassigned", limit=500)["results"]
    return [r for r in found if r["printing_id"] == card["printing_id"]]


def _held_cube(world, name, ids):
    cube = world.ok("create_cube", name=name)["cube"]["id"]
    world.ok("hold_cube_copies", id=cube, copy_ids=ids)
    return cube


def test_copies_a_cube_holds_are_reserved_everywhere_a_copy_says_where_it_is(world):
    ids = _copy_ids(world.two)
    assert _free_rows(world, world.two)[0]["qty"] == 2
    cube = _held_cube(world, "Held", ids)
    held = world.ok("get_cube", id=cube)["cube"]
    assert [(c["copy_id"], c["printing_id"], c["finish"], c["line"])
            for c in held["copies"]] == [
        (i, world.two["printing_id"], "nonfoil", None) for i in ids]
    assert "short 2" in world.refused("set_deck_lines", id=world.deck(),
                                      lines=[world.line(world.two, 2)])
    copies = world.ok("get_card", printing_id=world.two["printing_id"])["copies"]
    assert [(c["cube_id"], c["cube_name"], c["reserved"]) for c in copies] == [
        (cube, "Held", True)] * 2
    summary = world.ok("collection_summary")
    assert (summary["reserved_copies"], summary["available_copies"]) == (2, 2)
    assert _free_rows(world, world.two) == []
    assert "cube 'Held'" in world.refused("set_copy_status", copy_id=ids[0], status="sold")


def test_hold_cube_copies_refuses_a_copy_something_else_holds_and_changes_nothing(world):
    _held_cube(world, "Theirs", [world.two["copy_ids"][1]])
    mine = world.ok("create_cube", name="Mine")["cube"]["id"]
    free = world.two["copy_ids"][0]
    world.ok("set_deck_lines", id=world.deck(), lines=[world.line(world.one)])
    by_deck, by_cube = world.one["copy_ids"][0], world.two["copy_ids"][1]
    binder = world.other["copy_ids"][0]
    mcp_world.execute(world.db, "INSERT INTO binders (id, name, created_at, updated_at) "
                                "VALUES (1, 'b', 'now', 'now')")
    mcp_world.execute(world.db, "UPDATE collection SET binder_id = 1 WHERE id = ?", (binder,))
    bad = [(by_deck, "deck"), (by_cube, "cube 'Theirs'"), (binder, "binder")]
    for copy, why in bad:
        message = world.refused("hold_cube_copies", id=mine, copy_ids=[free, copy])
        assert f"copy {copy}" in message and why in message and f"copy {free}" not in message
    message = world.refused("hold_cube_copies", id=mine, copy_ids=[c for c, _ in bad])
    assert all(f"copy {c}" in message for c, _ in bad)
    assert world.ok("get_cube", id=mine)["cube"]["copies"] == []


def test_the_store_refuses_a_hold_on_a_copy_a_deck_or_another_cube_holds(world):
    import sqlite3
    a = world.ok("create_cube", name="A")["cube"]["id"]
    b = world.ok("create_cube", name="B")["cube"]["id"]
    deck = world.deck()
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    by_deck, free = world.one["copy_ids"][0], world.two["copy_ids"][0]
    insert = "INSERT INTO cube_copies (cube_id, collection_id) VALUES (?, ?)"
    with pytest.raises(sqlite3.DatabaseError, match="held by a deck"):
        mcp_world.execute(world.db, insert, (a, by_deck))
    mcp_world.execute(world.db, insert, (a, free))
    with pytest.raises(sqlite3.DatabaseError):
        mcp_world.execute(world.db, insert, (b, free))
    with pytest.raises(sqlite3.DatabaseError, match="held by a cube"):
        mcp_world.execute(
            world.db, "INSERT INTO deck_cards (deck_id, printing_id, collection_id) "
                      "VALUES (?, ?, ?)", (deck, world.two["printing_id"], free))


def test_cutting_a_line_leaves_its_copies_held_and_release_frees_them(world):
    oracle = mcp_world.query(
        world.db, "SELECT oracle_id FROM printings WHERE printing_id = ?",
        (world.two["printing_id"],))[0][0]
    ids = _copy_ids(world.two)
    cube = world.ok("create_cube", name="Lines")["cube"]["id"]
    world.ok("set_cube_line", id=cube, oracle_id=oracle, qty=1)
    world.ok("hold_cube_copies", id=cube, copy_ids=ids)
    held = world.ok("get_cube", id=cube)["cube"]
    assert [c["line"] for c in held["copies"]] == [oracle, None]
    world.ok("set_cube_line", id=cube, oracle_id=oracle, qty=0)
    cut = world.ok("get_cube", id=cube)["cube"]
    assert cut["lines"] == [] and [c["line"] for c in cut["copies"]] == [None, None]
    assert world.ok("collection_summary")["reserved_copies"] == 2
    world.ok("release_cube_copies", id=cube, copy_ids=ids)
    assert world.ok("get_cube", id=cube)["cube"]["copies"] == []
    assert world.ok("collection_summary")["reserved_copies"] == 0
    assert "does not hold" in world.refused("release_cube_copies", id=cube, copy_ids=ids)


def test_delete_cube_frees_the_copies_it_holds(world):
    cube = _held_cube(world, "Gone", _copy_ids(world.two))
    world.ok("delete_cube", id=cube, packs="detach")
    assert world.ok("collection_summary")["reserved_copies"] == 0
    world.ok("set_deck_lines", id=world.deck(), lines=[world.line(world.two, 2)])


def test_swap_deck_copy_refuses_a_copy_a_cube_holds_and_the_store_refuses_the_update(world):
    import sqlite3
    out, held = world.two["copy_ids"]
    deck = world.deck()
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.two)])
    _held_cube(world, "Keeps", [held])
    assert f"{held}" in world.refused("swap_deck_copy", id=deck, out_copy_id=out,
                                      in_copy_id=held)
    assert [c["copy_id"] for li in world.ok("get_deck", id=deck)["lines"]
            for c in li["copies"]] == [out]
    with pytest.raises(sqlite3.DatabaseError, match="held by a cube"):
        mcp_world.execute(world.db, "UPDATE deck_cards SET collection_id = ? "
                                    "WHERE collection_id = ?", (held, out))


def _pack_decks(world):
    """Three decks, each holding copies of a card."""
    a, b, c = world.deck("PackA"), world.deck("PackB"), world.deck("PackC")
    world.ok("set_deck_lines", id=a, lines=[world.line(world.two, 2)])
    world.ok("set_deck_lines", id=b, lines=[world.line(world.one, 1)])
    world.ok("set_deck_lines", id=c, lines=[])
    return a, b, c


def _deck_copy_ids(world, deck):
    return sorted(c["copy_id"] for li in world.ok("get_deck", id=deck)["lines"]
                  for c in li["copies"])


def test_decks_become_packs_the_cube_holds_and_removing_them_leaves_the_decks(world):
    a, b, c = _pack_decks(world)
    cube = world.ok("create_cube", name="Packs")["cube"]["id"]
    held = world.ok("add_cube_packs", id=cube, deck_ids=[a, b, c])["cube"]
    assert [(p["id"], p["name"], p["card_count"]) for p in held["packs"]] == [
        (a, "PackA", 2), (b, "PackB", 1), (c, "PackC", 0)]
    assert sorted((x["copy_id"], x["pack_id"]) for x in held["copies"]) == sorted(
        [(i, a) for i in _deck_copy_ids(world, a)] + [(i, b) for i in _deck_copy_ids(world, b)])
    assert world.ok("get_deck", id=a)["deck"]["cube_id"] == cube
    assert world.ok("get_deck", id=a)["deck"]["cube_name"] == "Packs"
    listed = {d["id"]: d for d in world.ok("list_decks")["decks"]}
    assert (listed[a]["cube_id"], listed[a]["cube_name"]) == (cube, "Packs")
    assert world.api("GET", f"/api/decks/{a}")["cube_id"] == cube
    kept = world.ok("remove_cube_packs", id=cube, deck_ids=[a, b])["cube"]
    assert [p["id"] for p in kept["packs"]] == [c] and kept["copies"] == []
    deck = world.ok("get_deck", id=a)
    assert deck["deck"]["cube_id"] is None and deck["deck"]["cube_name"] is None
    assert len(_deck_copy_ids(world, a)) == 2 and len(_deck_copy_ids(world, b)) == 1
    assert "not a pack of this cube" in world.refused(
        "remove_cube_packs", id=cube, deck_ids=[c, a])
    assert [p["id"] for p in world.ok("get_cube", id=cube)["cube"]["packs"]] == [c]


def test_add_cube_packs_refuses_a_deck_of_another_cube_and_changes_nothing(world):
    a, b, c = _pack_decks(world)
    theirs = world.ok("create_cube", name="Theirs")["cube"]["id"]
    mine = world.ok("create_cube", name="Mine")["cube"]["id"]
    world.ok("add_cube_packs", id=theirs, deck_ids=[b])
    message = world.refused("add_cube_packs", id=mine, deck_ids=[a, b, c])
    assert f"deck {b}" in message and "'Theirs'" in message
    assert world.ok("get_cube", id=mine)["cube"]["packs"] == []
    assert world.ok("get_deck", id=a)["deck"]["cube_id"] is None
    assert [p["id"] for p in world.ok("get_cube", id=theirs)["cube"]["packs"]] == [b]
    assert "does not exist" in world.refused("add_cube_packs", id=mine, deck_ids=[a, 99999])
    assert world.ok("get_cube", id=mine)["cube"]["packs"] == []


def test_delete_cube_detaches_or_deletes_its_packs_and_needs_a_mode(world):
    a, b, _ = _pack_decks(world)
    cube = world.ok("create_cube", name="Doomed")["cube"]["id"]
    world.ok("add_cube_packs", id=cube, deck_ids=[a, b])
    assert "'packs' is required" in world.refused("delete_cube", id=cube)
    assert "'packs' is required" in world.refused("delete_cube", id=cube, packs="keep")
    assert world.ok("get_cube", id=cube)["cube"]["packs"]
    world.ok("delete_cube", id=cube, packs="detach")
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM cube_packs")[0][0] == 0
    assert world.ok("get_deck", id=a)["deck"]["cube_id"] is None
    assert len(_deck_copy_ids(world, a)) == 2
    assert world.ok("collection_summary")["reserved_copies"] == 3
    again = world.ok("create_cube", name="Doomed again")["cube"]["id"]
    world.ok("add_cube_packs", id=again, deck_ids=[a, b])
    world.ok("delete_cube", id=again, packs="delete")
    assert "deck not found" in world.refused("get_deck", id=a)
    assert "deck not found" in world.refused("get_deck", id=b)
    assert world.ok("collection_summary")["reserved_copies"] == 0
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM cube_packs")[0][0] == 0


def test_a_pack_still_takes_set_deck_lines_swap_deck_copy_and_release_deck(world):
    a, b, _ = _pack_decks(world)
    cube = world.ok("create_cube", name="Ordinary")["cube"]["id"]
    world.ok("add_cube_packs", id=cube, deck_ids=[a, b])
    world.ok("set_deck_lines", id=a, lines=[world.line(world.two, 1)])
    assert len(_deck_copy_ids(world, a)) == 1
    out = _deck_copy_ids(world, a)[0]
    free = next(i for i in world.two["copy_ids"] if i != out)
    world.ok("swap_deck_copy", id=a, out_copy_id=out, in_copy_id=free)
    assert _deck_copy_ids(world, a) == [free]
    assert world.ok("release_deck", id=a)["released"] == 1
    assert _deck_copy_ids(world, a) == []
    assert world.ok("get_deck", id=a)["deck"]["cube_id"] == cube


def test_the_store_keeps_a_deck_a_pack_of_one_cube_and_no_pack_outlives_either_end(world):
    import sqlite3
    a, b, _ = _pack_decks(world)
    one = world.ok("create_cube", name="One")["cube"]["id"]
    two = world.ok("create_cube", name="Two")["cube"]["id"]
    world.ok("add_cube_packs", id=one, deck_ids=[a, b])
    with pytest.raises(sqlite3.DatabaseError):
        mcp_world.execute(world.db, "INSERT INTO cube_packs (deck_id, cube_id) VALUES (?, ?)",
                          (a, two))
    world.ok("delete_deck", id=a)
    assert [r[0] for r in mcp_world.query(world.db, "SELECT deck_id FROM cube_packs")] == [b]
    mcp_world.execute(world.db, "DELETE FROM cubes WHERE id = ?", (one,))
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM cube_packs")[0][0] == 0


def _alt_printing(world, card, printing_id="vw-alt"):
    """A second printing of the card, in a set of its own."""
    mcp_world.execute(world.db, "INSERT OR IGNORE INTO sets (set_code, set_name) "
                                "VALUES ('vw', 'View Set')")
    mcp_world.execute(
        world.db,
        "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, "
        "finishes) VALUES (?, ?, 'vw', '1', 'rare', '[\"nonfoil\"]')",
        (printing_id, _oracle(world, card)))
    return printing_id


def _new_copy(world, printing_id, status="owned"):
    mcp_world.execute(
        world.db,
        "INSERT INTO collection (printing_id, finish, acquired_at, source, status) "
        "VALUES (?, 'nonfoil', 'now', 'test', ?)", (printing_id, status))
    return mcp_world.query(world.db, "SELECT MAX(id) FROM collection")[0][0]


def _counts(line):
    return {k: line["counts"][k] for k in ("held", "on_order", "free", "elsewhere", "to_buy")}


def _view_world(world):
    """A cube listing card C twice (preferred: its own printing); one copy held in
    another printing, one ordered, one free, one on another deck."""
    oracle = _oracle(world, world.two)
    alt = _alt_printing(world, world.two)
    held, free = world.two["copy_ids"]
    mcp_world.execute(world.db, "UPDATE collection SET printing_id = ? WHERE id = ?",
                      (alt, held))
    ordered = _new_copy(world, world.two["printing_id"], "ordered")
    on_deck = _new_copy(world, world.two["printing_id"])
    world.add_copies(world.deck("Other"), [on_deck])
    cube = world.ok("create_cube", name="View")["cube"]["id"]
    world.ok("set_cube_line", id=cube, oracle_id=oracle, qty=2,
             printing_id=world.two["printing_id"])
    world.ok("hold_cube_copies", id=cube, copy_ids=[held])
    return cube, oracle, {"held": held, "free": free, "ordered": ordered, "deck": on_deck,
                          "alt": alt}


def test_a_line_shows_held_on_order_free_and_elsewhere_and_what_is_left_to_buy(world):
    cube_id, oracle, c = _view_world(world)
    before = world.snapshot()
    cube = world.ok("get_cube", id=cube_id)["cube"]
    line = _line(cube, oracle)
    assert _counts(line) == {"held": 1, "on_order": 1, "free": 1, "elsewhere": 1, "to_buy": 0}
    assert line["counts"]["short"] == 1
    assert [(x["copy_id"], x["printing_id"], x["finish"], x["pack_id"])
            for x in line["held"]] == [(c["held"], c["alt"], "nonfoil", None)]
    assert [x["copy_id"] for x in line["on_order"]] == [c["ordered"]]
    assert [x["copy_id"] for x in line["free"]] == [c["free"]]
    assert [(x["copy_id"], x["holder"]["kind"], x["holder"]["name"])
            for x in line["elsewhere"]] == [(c["deck"], "deck", "Other")]
    assert cube["buy_list"] == [] and cube["not_on_list"] == []
    assert world.snapshot() == before


def test_the_cube_view_is_the_same_through_the_api(world):
    cube_id, oracle, c = _view_world(world)
    mcp_world.execute(world.db, "INSERT INTO binders (id, name, created_at, updated_at) "
                                "VALUES (7, 'Shelf', 'now', 'now')")
    binder_copy = _new_copy(world, world.two["printing_id"])
    mcp_world.execute(world.db, "UPDATE collection SET binder_id = 7 WHERE id = ?",
                      (binder_copy,))
    via_mcp = world.ok("get_cube", id=cube_id)["cube"]
    via_api = world.api("GET", f"/api/cubes/{cube_id}")
    line = _line(via_api, oracle)
    assert _counts(line) == {"held": 1, "on_order": 1, "free": 1, "elsewhere": 2, "to_buy": 0}
    assert [x["holder"]["name"] for x in line["elsewhere"]] == ["Other", "Shelf"]
    assert via_api["lines"] == via_mcp["lines"]
    assert via_api["buy_list"] == via_mcp["buy_list"] and via_api["not_on_list"] == []


def _ordered_for_cube(world):
    """A cube listing card C twice, with one copy of it on order and held by nothing."""
    oracle = _oracle(world, world.two)
    created = world.ok("create_order", lines=[_order_line(world.two)])
    order_id, ordered = created["order"]["id"], created["copies"][0]["copy_id"]
    cube = world.ok("create_cube", name="Waiting")["cube"]["id"]
    world.ok("set_cube_line", id=cube, oracle_id=oracle, qty=2)
    return cube, oracle, order_id, ordered


def _on_order(line):
    return {k: line["counts"][k] for k in ("held", "held_on_order", "on_order", "short")}


def test_a_cube_holds_an_ordered_copy_and_counts_it_as_on_order_not_short(world):
    cube_id, oracle, _, ordered = _ordered_for_cube(world)
    before = _line(world.ok("get_cube", id=cube_id)["cube"], oracle)["counts"]["short"]
    world.ok("hold_cube_copies", id=cube_id, copy_ids=[ordered])
    cube = world.ok("get_cube", id=cube_id)["cube"]
    line = _line(cube, oracle)
    assert _on_order(line) == {"held": 0, "held_on_order": 1, "on_order": 0, "short": before - 1}
    assert [x["copy_id"] for x in line["held_on_order"]] == [ordered]
    assert [c["copy_id"] for c in cube["copies"]] == [ordered]


def test_receiving_an_order_keeps_the_copy_in_the_cube_as_held(world):
    cube_id, oracle, order_id, ordered = _ordered_for_cube(world)
    world.ok("hold_cube_copies", id=cube_id, copy_ids=[ordered])
    world.ok("receive_order", id=order_id)
    cube = world.ok("get_cube", id=cube_id)["cube"]
    assert _status(world, ordered) == "owned"
    assert _on_order(_line(cube, oracle)) == {
        "held": 1, "held_on_order": 0, "on_order": 0, "short": 1}
    assert [c["copy_id"] for c in cube["copies"]] == [ordered]


def test_receiving_one_copy_over_the_page_keeps_the_cube_hold(world):
    cube_id, oracle, _, ordered = _ordered_for_cube(world)
    world.ok("hold_cube_copies", id=cube_id, copy_ids=[ordered])
    assert _page(world, "POST", f"/api/collection/{ordered}/receive").json()["received"]
    cube = world.ok("get_cube", id=cube_id)["cube"]
    assert [x["copy_id"] for x in _line(cube, oracle)["held"]] == [ordered]


def test_deleting_an_ordered_copy_a_cube_holds_leaves_the_line_short_again(world):
    cube_id, oracle, _, ordered = _ordered_for_cube(world)
    held = world.ok("hold_cube_copies", id=cube_id, copy_ids=[ordered])
    short = _line(held, oracle)["counts"]["short"]
    world.ok("delete_copy", copy_id=ordered)
    cube = world.ok("get_cube", id=cube_id)["cube"]
    assert cube["copies"] == []
    assert _line(cube, oracle)["counts"]["short"] == short + 1


def test_the_page_deletes_an_ordered_copy_a_cube_holds_and_releases_it(world):
    cube_id, _, _, ordered = _ordered_for_cube(world)
    # Straight into the store, so the delete rule is what this judges, not the hold rule.
    mcp_world.execute(world.db, "INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, ?)",
                      (ordered, cube_id))
    reply = _page(world, "DELETE", f"/api/collection/{ordered}?confirm=true")
    assert reply.status_code == 200, reply.text
    assert not _exists(world, ordered)
    assert world.ok("get_cube", id=cube_id)["cube"]["copies"] == []


def test_the_api_holds_an_ordered_copy_and_reads_the_same_counts_as_the_tools(world):
    cube_id, oracle, _, ordered = _ordered_for_cube(world)
    world.api("POST", f"/api/cubes/{cube_id}/hold", json={"copy_ids": [ordered]})
    via_api = world.api("GET", f"/api/cubes/{cube_id}")
    assert _on_order(_line(via_api, oracle)) == {
        "held": 0, "held_on_order": 1, "on_order": 0, "short": 1}
    assert via_api["lines"] == world.ok("get_cube", id=cube_id)["cube"]["lines"]


def test_an_ordered_copy_past_the_quantity_is_listed_as_not_on_the_list(world):
    cube_id, oracle, _, ordered = _ordered_for_cube(world)
    world.ok("set_cube_line", id=cube_id, oracle_id=oracle, qty=2)
    world.ok("hold_cube_copies", id=cube_id, copy_ids=[*_copy_ids(world.two), ordered])
    cube = world.ok("get_cube", id=cube_id)["cube"]
    assert [x["copy_id"] for x in cube["not_on_list"]] == [ordered]
    assert [c["copy_id"] for c in cube["copies"] if c["line"] is None] == [ordered]


def test_a_cube_still_refuses_an_ordered_copy_something_else_holds(world):
    cube_id, _, _, ordered = _ordered_for_cube(world)
    deck = world.deck("Theirs")
    world.add_copies(deck, [ordered])
    assert "held by deck 'Theirs'" in world.refused(
        "hold_cube_copies", id=cube_id, copy_ids=[ordered])
    assert world.ok("get_cube", id=cube_id)["cube"]["copies"] == []


def test_a_cube_delete_rule_still_refuses_an_ordered_copy_a_deck_holds(world):
    _, _, _, ordered = _ordered_for_cube(world)
    world.add_copies(world.deck("Theirs"), [ordered])
    assert "reserved by deck 'Theirs'" in world.refused("delete_copy", copy_id=ordered)


def test_a_list_only_cube_shows_free_elsewhere_and_to_buy_and_buys_at_the_preferred_printing(world):
    oracle = _oracle(world, world.two)
    world.ok("set_deck_lines", id=world.deck(), lines=[world.line(world.one)])
    cube_id = world.ok("create_cube", name="Listy")["cube"]["id"]
    world.ok("set_cube_line", id=cube_id, oracle_id=oracle, qty=5,
             printing_id=world.two["printing_id"])
    world.ok("set_cube_line", id=cube_id, oracle_id=_oracle(world, world.one), qty=3)
    cube = world.ok("get_cube", id=cube_id)["cube"]
    assert _counts(_line(cube, oracle)) == {
        "held": 0, "on_order": 0, "free": 2, "elsewhere": 0, "to_buy": 3}
    assert _counts(_line(cube, _oracle(world, world.one))) == {
        "held": 0, "on_order": 0, "free": 0, "elsewhere": 1, "to_buy": 3}
    assert sorted((b["oracle_id"], b["qty"], b["printing_id"]) for b in cube["buy_list"]) == \
        sorted([(oracle, 3, world.two["printing_id"]), (_oracle(world, world.one), 3, None)])
    assert cube["copies"] == []


def test_a_copy_a_pack_holds_is_held_by_the_cube_and_not_free_for_another_cube(world):
    oracle = _oracle(world, world.two)
    pack = world.deck("Pack")
    world.ok("set_deck_lines", id=pack, lines=[world.line(world.two, 1)])
    mine = world.ok("create_cube", name="Mine")["cube"]["id"]
    theirs = world.ok("create_cube", name="Theirs")["cube"]["id"]
    for cube in (mine, theirs):
        world.ok("set_cube_line", id=cube, oracle_id=oracle, qty=2)
    world.ok("add_cube_packs", id=mine, deck_ids=[pack])
    line = _line(world.ok("get_cube", id=mine)["cube"], oracle)
    assert _counts(line) == {"held": 1, "on_order": 0, "free": 1, "elsewhere": 0, "to_buy": 0}
    assert line["held"][0]["pack_id"] == pack
    other = _line(world.ok("get_cube", id=theirs)["cube"], oracle)
    assert _counts(other) == {"held": 0, "on_order": 0, "free": 1, "elsewhere": 1, "to_buy": 1}
    assert (other["elsewhere"][0]["holder"]["name"], other["elsewhere"][0]["holder"]["cube_name"]) \
        == ("Pack", "Mine")


def test_a_cut_line_and_a_copy_past_the_quantity_are_listed_as_not_on_the_list(world):
    oracle = _oracle(world, world.two)
    ids = _copy_ids(world.two)
    cube_id = world.ok("create_cube", name="Extra")["cube"]["id"]
    world.ok("set_cube_line", id=cube_id, oracle_id=oracle, qty=1)
    world.ok("hold_cube_copies", id=cube_id, copy_ids=ids)
    cube = world.ok("get_cube", id=cube_id)["cube"]
    assert _counts(_line(cube, oracle))["held"] == 2
    assert [(x["copy_id"], x["oracle_id"]) for x in cube["not_on_list"]] == [(ids[1], oracle)]
    world.ok("set_cube_line", id=cube_id, oracle_id=oracle, qty=0)
    cut = world.ok("get_cube", id=cube_id)["cube"]
    assert cut["lines"] == []
    assert [x["copy_id"] for x in cut["not_on_list"]] == ids
    assert [c["copy_id"] for c in cut["copies"]] == ids


def _totals_of_document(cube):
    """What ``list_cubes`` should say of a cube, read off its ``get_cube`` document."""
    return {**{total: sum(ln["counts"][count] for ln in cube["lines"]) for total, count in (
        ("held", "held"), ("on_order", "held_on_order"), ("to_buy", "to_buy"))},
        "packs": [(p["id"], p["name"]) for p in cube["packs"]]}


def _totals_listed(cube):
    return {**{total: cube[total] for total in ("held", "on_order", "to_buy")},
            "packs": [(p["id"], p["name"]) for p in cube["packs"]]}


def test_list_cubes_totals_each_cubes_lines_and_names_its_packs(world):
    a, b, c = _pack_decks(world)
    full = world.ok("create_cube", name="Full", metadata={"kind": "set"})["cube"]["id"]
    # Lists the same card and holds its own copies: neither cube is credited with the other's.
    other = world.ok("create_cube", name="Other")["cube"]["id"]
    empty = world.ok("create_cube", name="Empty")["cube"]["id"]
    world.ok("add_cube_packs", id=full, deck_ids=[b, a])
    oracle = _oracle(world, world.two)
    held_ordered = _new_copy(world, world.two["printing_id"], "ordered")
    _new_copy(world, world.two["printing_id"], "ordered")  # on order, held by nothing
    _new_copy(world, world.two["printing_id"])  # free
    world.ok("set_cube_line", id=full, oracle_id=oracle, qty=10)
    world.ok("hold_cube_copies", id=full, copy_ids=[held_ordered])
    _cube_set(world)
    world.ok("set_cube_line", id=full, oracle_id="cu-r", qty=2)  # nothing fills it
    world.ok("set_cube_line", id=other, oracle_id=oracle, qty=10)
    world.ok("hold_cube_copies", id=other,
             copy_ids=[_new_copy(world, world.two["printing_id"]) for _ in range(3)])
    packed = world.deck("Theirs")
    world.add_copies(packed, [_new_copy(world, world.two["printing_id"])])
    world.ok("add_cube_packs", id=other, deck_ids=[packed])
    want = {i: _totals_of_document(world.ok("get_cube", id=i)["cube"])
            for i in (full, other, empty)}
    assert want[other]["held"] == 4 and want[full]["held"] != 4

    listed = {c["id"]: _totals_listed(c) for c in world.ok("list_cubes")["cubes"]}

    assert listed == want
    assert [want[full][k] > 0 for k in ("held", "on_order", "to_buy")] == [True, True, True]
    assert [i for i, _ in want[full]["packs"]] == sorted([a, b])
    assert listed[empty] == {"held": 0, "on_order": 0, "to_buy": 0, "packs": []}
    filtered = world.ok("list_cubes", metadata={"kind": "set"})["cubes"]
    assert {c["id"]: _totals_listed(c) for c in filtered} == {full: want[full]}


_ISD = {"kind": "set", "set_code": "isd"}


def _metadata_of(world, cube_id):
    return world.ok("get_cube", id=cube_id)["cube"]["metadata"]


def test_a_cube_returns_the_metadata_it_was_created_with(world):
    metadata = {"kind": "set", "set_code": "isd", "commons": 2, "foil": False, "rate": 0.1 + 0.2}
    made = world.ok("create_cube", name="Tagged", metadata=metadata)["cube"]
    bare = world.ok("create_cube", name="Bare")["cube"]
    listed = {c["name"]: c["metadata"] for c in world.ok("list_cubes")["cubes"]}
    for got in (made["metadata"], _metadata_of(world, made["id"]), listed["Tagged"]):
        assert got == metadata
        assert [type(got[k]) for k in metadata] == [type(v) for v in metadata.values()]
    assert bare["metadata"] == {} and listed["Bare"] == {}


def test_update_cube_replaces_clears_or_keeps_a_cubes_metadata(world):
    _cube_set(world)
    cube = world.ok("create_cube", name="C", metadata={"a": 1, "b": "x"})["cube"]["id"]
    assert world.ok("update_cube", id=cube, metadata={"c": True})["cube"]["metadata"] == {"c": True}
    assert world.ok("update_cube", id=cube, name="D")["cube"]["metadata"] == {"c": True}
    built = world.ok("build_cube_list", id=cube, set_code="zcb", no_basics=True,
                     qty={"common": 1, "uncommon": 1, "rare": 1, "mythic": 1})["cube"]
    assert built["metadata"] == {"c": True}
    assert world.ok("update_cube", id=cube, metadata={})["cube"]["metadata"] == {}
    assert _metadata_of(world, cube) == {}


def test_list_cubes_filters_by_metadata_whatever_the_cube_is_named(world):
    isd = world.ok("create_cube", name="B ISD", metadata=_ISD)["cube"]["id"]
    world.ok("create_cube", name="C DKA", metadata={"kind": "set", "set_code": "dka"})
    world.ok("create_cube", name="A Packs",
             metadata={"kind": "jumpstart", "packs": 18, "foil": True})

    def names(**arguments):
        return [c["name"] for c in world.ok("list_cubes", **arguments)["cubes"]]

    assert names(metadata=_ISD) == ["B ISD"]
    assert names(metadata={"kind": "set"}) == ["B ISD", "C DKA"]
    assert names(metadata={"packs": 18}) == ["A Packs"]
    assert names(metadata={"packs": "18"}) == []
    assert names(metadata={"foil": True}) == ["A Packs"]
    assert names(metadata={"foil": 1}) == []
    assert names(metadata={}) == names() == ["A Packs", "B ISD", "C DKA"]
    world.ok("update_cube", id=isd, name="Innistrad (Set)")
    found = world.ok("list_cubes", metadata=_ISD)["cubes"]
    assert [(c["id"], c["name"], c["metadata"]) for c in found] == [(isd, "Innistrad (Set)", _ISD)]


@pytest.mark.parametrize("metadata,named", [
    ({"qty": {"common": 2}}, "'qty'"),
    ({"tags": ["a"]}, "'tags'"),
    ({"gone": None}, "'gone'"),
    ({"": "x"}, "metadata key ''"),
    ({"huge": 2 ** 63}, "'huge'"),
    ("kind=set", "metadata"),
    (["kind"], "metadata"),
    (None, "metadata"),
])
def test_a_metadata_value_that_is_not_flat_is_refused_and_changes_nothing(world, metadata, named):
    cube = world.ok("create_cube", name="Existing")["cube"]["id"]
    before = _cube_rows(world)
    for tool, arguments in (("create_cube", {"name": "New"}), ("update_cube", {"id": cube}),
                            ("list_cubes", {})):
        assert named in world.refused(tool, **arguments, metadata=metadata)
    assert _cube_rows(world) == before
    assert _metadata_of(world, cube) == {}


def test_deleting_a_cube_deletes_its_metadata(world):
    cube = world.ok("create_cube", name="C", metadata={"a": 1})["cube"]["id"]
    world.ok("delete_cube", id=cube, packs="detach")
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM cube_metadata")[0][0] == 0


@pytest.mark.parametrize("key,type_,value", [
    ("", "string", "x"),
    ("k", "string", 1),
    ("k", "number", "1"),
    ("k", "number", float("inf")),
    ("k", "boolean", 2),
    ("k", "object", "{}"),
    ("k", "string", None),
])
def test_the_store_refuses_a_metadata_row_that_is_not_a_scalar(world, key, type_, value):
    cube = world.ok("create_cube", name="C")["cube"]["id"]
    with pytest.raises(sqlite3.IntegrityError):
        mcp_world.execute(
            world.db, "INSERT INTO cube_metadata (cube_id, key, type, value) VALUES (?, ?, ?, ?)",
            (cube, key, type_, value))


def test_list_cubes_returns_only_the_cubes_a_query_matches(world):
    _cube_set(world)

    def make(name, **fields):
        return world.ok("create_cube", name=name, **fields)["cube"]["id"]

    rule = make("Alpha Set", description="one of each", metadata={"v": 2})
    world.ok("build_cube_list", id=rule, set_code="zcb", no_basics=True,
             qty={"common": 1, "uncommon": 1, "rare": 1, "mythic": 1})
    packed = make("Bravo Packs", description="draft night", metadata={"v": 2})
    world.ok("add_cube_packs", id=packed, deck_ids=[world.built_deck()])
    ordered = make("Charlie Ordered")
    copy_id = world.one["copy_ids"][0]
    world.ok("set_cube_line", id=ordered, oracle_id=_oracle(world, world.one), qty=1)
    world.ok("hold_cube_copies", id=ordered, copy_ids=[copy_id])
    mcp_world.execute(world.db, "UPDATE collection SET status = 'ordered' WHERE id = ?",
                      (copy_id,))

    def names(**arguments):
        return [c["name"] for c in world.ok("list_cubes", **arguments)["cubes"]]

    every = ["Alpha Set", "Bravo Packs", "Charlie Ordered"]
    a, b, c = every
    for q, expected in (
        ("", every), ("bravo", [b]), ('"draft night"', [b]), ("each", [a]),
        ("s:ZCB", [a]), ("s:zc", []), ("is:rule", [a]), ("is:packs", [b]),
        # Alpha has copies to buy; Charlie has one on order.
        ("is:short", [a, c]), ("-is:short", [b]), ("-is:rule", [b, c]),
        ("is:short -is:rule", [c]), ("type:9", []),
    ):
        assert names(q=q) == expected, q
    assert names(q="draft", metadata={"v": 2}) == [b]
    assert names(q="is:short", metadata={"v": 2}) == [a]
    assert names(q="charlie", metadata={"v": 2}) == []
    listed = world.ok("list_cubes")["cubes"]
    assert world.ok("list_cubes", q="is:short")["cubes"] == [listed[0], listed[2]]


# ── Swaps ──


def _holds(world, cube):
    return sorted(c["copy_id"] for c in world.ok("get_cube", id=cube)["cube"]["copies"])


def _swap_world(world):
    """A cube holding an ordered copy of two and a copy of other, with both owned copies
    of two and one of one free. Returns (cube, ordered, other's copy, two's copies)."""
    cube, _, _, ordered = _ordered_for_cube(world)
    printed = world.other["copy_ids"][0]
    world.ok("hold_cube_copies", id=cube, copy_ids=[ordered, printed])
    return cube, ordered, printed, _copy_ids(world.two)


def test_a_swap_moves_every_pair_at_once_and_turned_round_restores_the_holds(world):
    cube, ordered, printed, (first, second) = _swap_world(world)
    before = _holds(world, cube)
    swaps = [{"out": ordered, "in": first}, {"out": printed, "in": None},
             {"out": None, "in": second}]

    world.ok("swap_cube_copies", id=cube, swaps=swaps)

    assert _holds(world, cube) == sorted([first, second])
    assert _status(world, ordered) == "ordered"  # still on its order, held by nothing
    line = _line(world.ok("get_cube", id=cube)["cube"], _oracle(world, world.two))
    assert [c["copy_id"] for c in line["on_order"]] == [ordered]
    assert line["on_order"][0]["set_code"] and line["on_order"][0]["collector_number"]

    world.ok("swap_cube_copies", id=cube,
             swaps=[{"out": s["in"], "in": s["out"]} for s in swaps])
    assert _holds(world, cube) == before


def test_a_refused_swap_names_every_copy_at_fault_and_moves_nothing(world):
    cube, ordered, _, (first, second) = _swap_world(world)
    theirs = _held_cube(world, "Theirs", [second])
    deck = world.deck("Pack")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    world.ok("add_cube_packs", id=cube, deck_ids=[deck])
    packed = world.one["copy_ids"][0]
    before = _holds(world, cube), _holds(world, theirs)

    message = world.refused("swap_cube_copies", id=cube, swaps=[
        {"out": ordered, "in": first}, {"out": packed, "in": None},
        {"out": 99999, "in": second}])

    assert f"copy {packed} is held by the cube's pack 'Pack'" in message
    assert "does not hold copy 99999" in message
    assert f"copy {second} is held by cube 'Theirs'" in message
    assert f"copy {first} " not in message and f"copy {ordered} " not in message
    assert (_holds(world, cube), _holds(world, theirs)) == before


@pytest.mark.parametrize("swaps,message", [
    ([], "swaps must be a list"),
    ("x", "swaps must be a list"),
    ([5], "an object with out and in"),
    ([{"out": 1, "into": 2}], "an object with out and in"),
    ([{"out": "1", "in": None}], "a copy id or null"),
    ([{"out": True, "in": None}], "a copy id or null"),
    ([{"out": None, "in": None}], "needs out, in or both"),
    ([{"out": 1, "in": 1}], "copy 1 is named twice"),
    ([{"out": None, "in": 2}, {"out": None, "in": 2}], "copy 2 is named twice"),
])
def test_a_swap_that_says_no_clear_move_is_refused_over_the_api(world, swaps, message):
    cube = world.ok("create_cube", name="Mine")["cube"]["id"]
    reply = _page(world, "POST", f"/api/cubes/{cube}/swap", json={"swaps": swaps})
    assert reply.status_code == 400 and message in reply.json()["error"], reply.text


def test_the_api_swaps_as_the_tool_does_and_answers_with_the_cube(world):
    cube, ordered, printed, (first, _) = _swap_world(world)
    out = world.api("POST", f"/api/cubes/{cube}/swap",
                    json={"swaps": [{"out": ordered, "in": first}]})
    assert sorted(c["copy_id"] for c in out["copies"]) == sorted([first, printed])


def test_the_copy_writes_answer_with_only_the_cards_they_touched(world):
    cube, ordered, printed, (first, second) = _swap_world(world)
    two, one = _oracle(world, world.two), _oracle(world, world.one)
    world.ok("set_cube_line", id=cube, oracle_id=one, qty=1)
    loose = _oracle(world, world.other)

    def check(answer, lines, extras=()):
        whole = world.ok("get_cube", id=cube)["cube"]
        listed = next(c for c in world.ok("list_cubes")["cubes"] if c["id"] == cube)
        assert answer == {
            "cube": {k: listed[k] for k in ("id", "name", "held", "on_order", "to_buy")},
            "lines": [ln for ln in whole["lines"] if ln["oracle_id"] in lines],
            "not_on_list": [c for c in whole["not_on_list"] if c["oracle_id"] in extras]}
        assert [ln["oracle_id"] for ln in answer["lines"]] == list(lines)

    check(world.ok("swap_cube_copies", id=cube, swaps=[{"out": ordered, "in": first}]), [two])
    check(world.ok("hold_cube_copies", id=cube, copy_ids=[second]), [two])
    check(world.ok("release_cube_copies", id=cube, copy_ids=[second]), [two])
    check(world.ok("set_cube_line", id=cube, oracle_id=one, qty=2), [one])
    check(world.ok("set_cube_line", id=cube, oracle_id=one, qty=0), [])
    # A copy of a card off the list has no line: it is said in not_on_list.
    world.ok("release_cube_copies", id=cube, copy_ids=[printed])
    answer = world.ok("hold_cube_copies", id=cube, copy_ids=[printed])
    check(answer, [], [loose])
    assert [c["copy_id"] for c in answer["not_on_list"]] == [printed]
