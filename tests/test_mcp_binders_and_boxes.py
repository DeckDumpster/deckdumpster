"""The binder and box tools on /mcp."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import pytest

from tests import mcp_world
from tests.mcp_world import _copies, provider, template, world  # noqa: F401 (fixtures)

EXPECTED_TOOLS = {
    "list_binders", "get_binder", "create_binder", "update_binder", "delete_binder",
    "set_binder_position", "add_binder_copies", "remove_binder_copies", "move_binder_copies",
    "list_boxes", "get_box", "create_box", "update_box", "delete_box", "add_box_copies",
    "remove_box_copies", "move_box_copies",
}


def _binder(world, name="Shelf", copy_ids=(), **fields):
    binder = world.ok("create_binder", name=name, **fields)["binder"]["id"]
    if copy_ids:
        world.ok("add_binder_copies", id=binder, copy_ids=list(copy_ids))
    return binder


def _binder_copy_ids(world, binder):
    return sorted(c["copy_id"] for c in world.ok("get_binder", id=binder)["copies"])


def _binder_state(world):
    return [mcp_world.query(world.db, sql) for sql in (
        "SELECT * FROM binders ORDER BY id",
        "SELECT id, binder_id FROM collection ORDER BY id",
        "SELECT * FROM deck_cards ORDER BY id",
        "SELECT * FROM movement_log ORDER BY id")]


def test_a_created_binder_holds_its_copies_and_is_listed_with_their_count(world):
    fields = {"name": "Trades", "description": "spares", "color": "blue",
              "binder_type": "9-pocket", "storage_location": "shelf 2"}
    binder = world.ok("create_binder", **fields)["binder"]["id"]
    added = world.ok("add_binder_copies", id=binder, copy_ids=world.two["copy_ids"])
    got = world.ok("get_binder", id=binder)
    assert added == got
    assert {k: got["binder"][k] for k in fields} == fields
    assert got["binder"]["card_count"] == 2
    assert [(c["copy_id"], c["name"]) for c in got["copies"]] == [
        (i, world.two["name"]) for i in world.two["copy_ids"]]
    listed = world.ok("list_binders")["binders"]
    assert [(b["id"], b["name"], b["card_count"]) for b in listed] == [(binder, "Trades", 2)]
    assert listed == world.api("GET", "/api/binders")


def test_move_binder_copies_puts_both_copies_in_the_other_binder(world):
    a = _binder(world, "A", world.two["copy_ids"])
    b = _binder(world, "B")
    moved = world.ok("move_binder_copies", id=b, copy_ids=world.two["copy_ids"])
    assert moved["binder"]["id"] == b
    assert _binder_copy_ids(world, a) == []
    assert [(c["binder_id"], c["binder_name"]) for c in _copies(world, world.two)] == [
        (b, "B"), (b, "B")]


def test_update_binder_renames_and_keeps_the_id_and_copies(world):
    binder = _binder(world, "Old", world.two["copy_ids"], description="d", color="red")
    updated = world.ok("update_binder", id=binder, name="New", color="")["binder"]
    assert (updated["id"], updated["name"], updated["description"], updated["color"]) == (
        binder, "New", "d", None)
    assert _binder_copy_ids(world, binder) == world.two["copy_ids"]


def test_delete_binder_leaves_its_copies_in_no_binder(world):
    binder = _binder(world, "Gone", world.two["copy_ids"])
    assert world.ok("delete_binder", id=binder) == {"deleted": binder}
    assert world.ok("list_binders") == {"binders": []}
    assert [(c["status"], c["binder_id"]) for c in _copies(world, world.two)] == [
        ("owned", None), ("owned", None)]
    # The history keeps its rows and lets go of the deleted binder's id.
    assert mcp_world.query(
        world.db, "SELECT from_binder_id, to_binder_id, note FROM movement_log "
                  "ORDER BY id") == [(None, None, None)] * 2 + [(None, None, "binder deleted")] * 2


def test_remove_binder_copies_takes_out_only_the_copies_named(world):
    first, second = world.two["copy_ids"]
    binder = _binder(world, copy_ids=world.two["copy_ids"])
    got = world.ok("remove_binder_copies", id=binder, copy_ids=[first])
    assert [c["copy_id"] for c in got["copies"]] == [second]
    assert [c["binder_id"] for c in _copies(world, world.two)] == [None, binder]


def _positions(world, binder):
    return [(c["id"], c["page"], c["slot"])
            for c in world.api("GET", f"/api/binders/{binder}/cards")]


def _position(world, binder, copy_id, page, slot):
    return world.api("PUT", f"/api/binders/{binder}/cards/{copy_id}",
                     json={"page": page, "slot": slot})


def test_the_binder_card_list_returns_positions_sorted_by_page_then_slot(world):
    a, b = world.two["copy_ids"]
    c, = world.one["copy_ids"]
    d, = world.other["copy_ids"]
    binder = _binder(world, copy_ids=[a, b, c, d])
    _position(world, binder, a, 2, 1)
    _position(world, binder, c, 1, 9)
    _position(world, binder, d, 1, 2)
    assert _positions(world, binder) == [(d, 1, 2), (c, 1, 9), (a, 2, 1), (b, None, None)]
    _position(world, binder, d, None, None)
    assert _positions(world, binder)[0] == (c, 1, 9)
    assert dict((i, (p, s)) for i, p, s in _positions(world, binder))[d] == (None, None)


@pytest.mark.parametrize("move", ["api_move", "tool_move", "remove", "delete", "to_deck"])
def test_a_copy_that_leaves_its_binder_has_no_position(world, move):
    copy, = world.one["copy_ids"]
    binder = _binder(world, "A", [copy])
    other = _binder(world, "B")
    _position(world, binder, copy, 3, 4)
    if move == "api_move":
        world.api("POST", f"/api/binders/{other}/cards/move", json={"collection_ids": [copy]})
    elif move == "tool_move":
        world.ok("move_binder_copies", id=other, copy_ids=[copy])
    elif move == "remove":
        world.ok("remove_binder_copies", id=binder, copy_ids=[copy])
    elif move == "delete":
        world.ok("delete_binder", id=binder)
    else:
        deck = world.built_deck()
        world.api("POST", "/api/decks/%d/cards/move" % deck, json={"collection_ids": [copy]})
    assert mcp_world.query(
        world.db, "SELECT binder_page, binder_slot FROM collection WHERE id = ?",
        (copy,)) == [(None, None)]


def test_moving_a_copy_to_the_binder_it_is_in_keeps_its_position(world):
    copy, = world.one["copy_ids"]
    binder = _binder(world, copy_ids=[copy])
    _position(world, binder, copy, 3, 4)
    world.ok("move_binder_copies", id=binder, copy_ids=[copy])
    assert _positions(world, binder) == [(copy, 3, 4)]


def test_the_binder_endpoints_take_slots_per_page_on_create_and_update(world):
    made = world.api("POST", "/api/binders", json={"name": "A", "slots_per_page": 4})
    assert made["slots_per_page"] == 4
    url = f"/api/binders/{made['id']}"
    assert world.api("PUT", url, json={"slots_per_page": 16})["slots_per_page"] == 16
    headers = {"Authorization": f"Bearer {world.tokens['alice']}"}
    for bad in (0, None, "4"):
        assert world.client.put(url, json={"slots_per_page": bad}, headers=headers).status_code == 400
    assert world.client.post("/api/binders", json={"name": "B", "slots_per_page": 0},
                             headers=headers).status_code == 400
    assert [b["slots_per_page"] for b in world.api("GET", "/api/binders")] == [16]


def test_set_binder_position_sets_reads_and_clears_a_position(world):
    copy, = world.one["copy_ids"]
    binder = _binder(world, copy_ids=[copy])
    got = world.ok("set_binder_position", id=binder, copy_id=copy, page=2, slot=5)
    assert got == world.ok("get_binder", id=binder)
    assert [(c["copy_id"], c["page"], c["slot"]) for c in got["copies"]] == [(copy, 2, 5)]
    cleared = world.ok("set_binder_position", id=binder, copy_id=copy, page=None, slot=None)
    assert [(c["page"], c["slot"]) for c in cleared["copies"]] == [(None, None)]


@pytest.mark.parametrize("page,slot", [(1, None), (None, 1), (0, 1), (1, 0), (1, 10),
                                       (1.5, 1), ("1", 1), (True, 1)])
def test_a_position_that_is_not_a_slot_of_the_binder_is_refused(world, page, slot):
    copy, = world.one["copy_ids"]
    binder = _binder(world, copy_ids=[copy])
    r = world.client.put(f"/api/binders/{binder}/cards/{copy}", json={"page": page, "slot": slot},
                         headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert r.status_code == 400, r.text
    assert _positions(world, binder) == [(copy, None, None)]


def test_a_position_is_refused_for_a_copy_that_is_not_in_the_binder(world):
    copy, = world.one["copy_ids"]
    binder = _binder(world)
    assert "not in this binder" in world.refused(
        "set_binder_position", id=binder, copy_id=copy, page=1, slot=1)


def test_slots_per_page_is_the_binders_own_setting(world):
    copy, = world.one["copy_ids"]
    binder = _binder(world, "Big", [copy], slots_per_page=12)
    assert world.ok("get_binder", id=binder)["binder"]["slots_per_page"] == 12
    assert _binder(world, "Plain") and world.ok("list_binders")["binders"][1]["slots_per_page"] == 9
    world.ok("set_binder_position", id=binder, copy_id=copy, page=1, slot=12)
    # Shrinking the page under a filled slot would leave a position the binder has not got.
    world.refused("update_binder", id=binder, slots_per_page=4)
    assert world.ok("get_binder", id=binder)["binder"]["slots_per_page"] == 12
    assert world.ok("update_binder", id=binder, slots_per_page=18)["binder"]["slots_per_page"] == 18


@pytest.mark.parametrize("tool", ["add_binder_copies", "move_binder_copies"])
def test_a_copy_a_deck_holds_stays_on_the_deck_and_out_of_the_binder(world, tool):
    deck = world.deck("Held")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    binder = _binder(world)
    before = _binder_state(world)
    world.refused(tool, id=binder, copy_ids=world.one["copy_ids"])
    assert _binder_state(world) == before


def test_moving_a_cube_held_binder_copy_keeps_it_in_the_cube(world):
    copy_id = world.one["copy_ids"][0]
    cube = world.ok("create_cube", name="C")["cube"]["id"]
    world.ok("hold_cube_copies", id=cube, copy_ids=[copy_id])
    a, b = _binder(world, "A"), _binder(world, "B")
    mcp_world.execute(world.db, "UPDATE collection SET binder_id = ? WHERE id = ?", (a, copy_id))
    world.ok("move_binder_copies", id=b, copy_ids=[copy_id])
    (copy,) = _copies(world, world.one)
    assert (copy["binder_id"], copy["cube_id"]) == (b, cube)


@pytest.mark.parametrize("tool", [
    "add_binder_copies", "remove_binder_copies", "move_binder_copies"])
def test_one_bad_copy_refuses_the_whole_call_and_changes_nothing(world, tool):
    first, second = world.two["copy_ids"]
    a = _binder(world, "A", [first])
    b = _binder(world, "B")
    target, good = {"add_binder_copies": (b, second), "remove_binder_copies": (a, first),
                    "move_binder_copies": (b, first)}[tool]
    before = _binder_state(world)
    assert "999" in world.refused(tool, id=target, copy_ids=[good, 999])
    assert _binder_state(world) == before


@pytest.mark.parametrize("tool,extra", [
    ("get_binder", {}), ("update_binder", {"name": "X"}), ("delete_binder", {}),
    ("add_binder_copies", {"copy_ids": [1]}), ("remove_binder_copies", {"copy_ids": [1]}),
    ("move_binder_copies", {"copy_ids": [1]})])
def test_an_unknown_or_another_tenants_binder_is_not_found(world, tool, extra):
    binder = _binder(world)
    assert "not found" in world.refused(tool, id=999, **extra)
    assert "not found" in world.refused(tool, who="bobby", id=binder, **extra)


@pytest.mark.parametrize("tool,arguments", [
    ("create_binder", {"name": "  "}), ("update_binder", {"name": ""}),
    ("update_binder", {"nope": "x"})])
def test_a_binder_is_never_left_unnamed_and_takes_no_unknown_key(world, tool, arguments):
    binder = _binder(world)
    before = _binder_state(world)
    if tool == "update_binder":
        arguments = {"id": binder, **arguments}
    world.refused(tool, **arguments)
    assert _binder_state(world) == before


@pytest.mark.parametrize("method,url,body,status", [
    ("POST", "/api/binders", {"name": " "}, 400),
    ("PUT", "/api/binders/{binder}", {"name": ""}, 400),
    ("POST", "/api/binders/999/cards", {"collection_ids": [1]}, 404),
    ("DELETE", "/api/binders/{binder}/cards", {"collection_ids": [1]}, 409),
    ("POST", "/api/binders/{binder}/cards/move", {"collection_ids": [999]}, 409),
])
def test_the_binder_routes_refuse_what_the_binder_tools_refuse(world, method, url, body, status):
    binder = _binder(world)
    before = _binder_state(world)
    r = world.client.request(
        method, url.format(binder=binder), json=body,
        headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert r.status_code == status, r.text
    assert _binder_state(world) == before


def test_get_card_names_the_box_filled_over_the_api(world):
    box = world.api("POST", "/api/boxes", json={"name": "Shoebox"})["id"]
    copies = world.one["copy_ids"]
    world.api("POST", f"/api/boxes/{box}/cards", json={"collection_ids": copies})
    card = world.ok("get_card", printing_id=world.one["printing_id"])
    assert [(c["box_id"], c["box_name"]) for c in card["copies"]] == [(box, "Shoebox")]


def test_the_box_tools_create_fill_move_and_delete(world):
    first, second = world.two["copy_ids"]
    made = world.ok("create_box", name="Bulk", description="spares")
    box = made["box"]["id"]
    assert (made["box"]["name"], made["copies"]) == ("Bulk", [])
    assert world.ok("update_box", id=box, name="Commons")["box"]["description"] == "spares"
    assert world.ok("update_box", id=box, description="")["box"]["description"] is None
    assert [b["name"] for b in world.ok("list_boxes")["boxes"]] == ["Commons"]

    filled = world.ok("add_box_copies", id=box, copy_ids=[first, second])
    assert sorted(c["copy_id"] for c in filled["copies"]) == [first, second]
    assert [c["status"] for c in filled["copies"]] == ["owned", "owned"]
    assert world.ok("get_box", id=box)["box"]["card_count"] == 2
    out = world.ok("remove_box_copies", id=box, copy_ids=[second])
    assert [c["copy_id"] for c in out["copies"]] == [first]

    binder = world.api("POST", "/api/binders", json={"name": "Rares"})["id"]
    assert world.ok("move_box_copies", copy_ids=[first], binder_id=binder)["moved"] == 1
    assert world.ok("get_box", id=box)["copies"] == []
    other = world.ok("create_box", name="Other")["box"]["id"]
    world.ok("move_box_copies", copy_ids=[first, second], box_id=other)
    card = world.ok("get_card", printing_id=world.two["printing_id"])
    assert [(c["binder_id"], c["box_id"]) for c in card["copies"]] == [(None, other)] * 2

    assert world.ok("delete_box", id=other) == {"deleted": other}
    card = world.ok("get_card", printing_id=world.two["printing_id"])
    assert [(c["copy_id"], c["box_id"]) for c in card["copies"]] == [
        (first, None), (second, None)]


def test_the_box_tools_refuse_and_change_nothing(world):
    first, second = world.two["copy_ids"]
    box = world.ok("create_box", name="Bulk")["box"]["id"]
    world.ok("add_box_copies", id=box, copy_ids=[first])
    other = world.ok("create_box", name="Other")["box"]["id"]
    assert "already assigned" in world.refused(
        "add_box_copies", id=other, copy_ids=[second, first])
    assert world.ok("get_box", id=other)["copies"] == []
    assert "not found" in world.refused("get_box", id=999)
    assert "not found" in world.refused("delete_box", id=999)
    assert "name" in world.refused("create_box", name="")
    assert "exactly one" in world.refused("move_box_copies", copy_ids=[first])
    assert "exactly one" in world.refused(
        "move_box_copies", copy_ids=[first], box_id=other, binder_id=1)
    assert "not found" in world.refused("move_box_copies", copy_ids=[first], binder_id=999)
    assert world.ok("list_boxes", who="bobby") == {"boxes": []}


def _matched(world, tool, key, q):
    return [r["name"] for r in world.ok(tool, q=q)[key]]


def test_list_binders_returns_only_the_binders_a_query_matches(world):
    _binder(world, "Alpha", description="spare rares", color="Dark Blue",
            binder_type="9-pocket", storage_location="hall shelf")
    _binder(world, "Bravo", binder_type="4-pocket", color="red",
            storage_location="closet")
    every = ["Alpha", "Bravo"]
    for q, expected in (
        ("", every), ("alp", ["Alpha"]), ("rares", ["Alpha"]), ("closet", ["Bravo"]),
        ('"HALL SHELF"', ["Alpha"]), ("type:9", ["Alpha"]), ("type=pocket", every),
        ("color:blue", ["Alpha"]), ("color:red", ["Bravo"]), ("-type:9", ["Bravo"]),
        ("pocket", []), ("type:pocket closet", ["Bravo"]), ("is:empty", []),
    ):
        assert _matched(world, "list_binders", "binders", q) == expected, q
    listed = world.ok("list_binders")["binders"]
    assert world.ok("list_binders", q="closet")["binders"] == listed[1:]


def test_list_boxes_returns_only_the_boxes_a_query_matches(world):
    world.ok("create_box", name="Shoebox", description="bulk commons")
    world.ok("create_box", name="Tin")
    every = ["Shoebox", "Tin"]
    for q, expected in (
        ("", every), ("shoe", ["Shoebox"]), ("commons", ["Shoebox"]),
        ('"bulk commons"', ["Shoebox"]), ("-commons", ["Tin"]), ("bulk tin", []),
        ("type:9", []),
    ):
        assert _matched(world, "list_boxes", "boxes", q) == expected, q
    listed = world.ok("list_boxes")["boxes"]
    assert world.ok("list_boxes", q="tin")["boxes"] == listed[1:]
