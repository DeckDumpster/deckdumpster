"""The deck and deck group tools on /mcp."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import json
from collections import Counter
from contextlib import closing

import pytest

from mtg_collector.db.connection import open_connection
from mtg_collector.db.models import CollectionEntry, CollectionRepository
from mtg_collector.db.schema import _migrate_v65_to_v66
from mtg_collector.mcp_digest import lines_digest
from tests import mcp_world
from tests.mcp_world import (  # noqa: F401 (fixtures)
    _copy,
    _hold_by_cube,
    _page,
    provider,
    template,
    world,
)

EXPECTED_TOOLS = {
    "list_decks", "get_deck", "create_deck", "update_deck", "set_deck_lines", "swap_deck_copy",
    "add_deck_card", "add_deck_copies", "remove_deck_copies", "move_deck_copies",
    "move_deck_line", "release_deck",
    "delete_deck",
    "validate_deck", "play_deck", "list_groups", "get_group", "create_group", "update_group", "delete_group",
}


def test_create_deck_returns_the_deck_and_list_decks_lists_it(world):
    created = world.ok("create_deck", name="Goblins", format="commander", description="d")
    assert created["lines"] == []
    assert (created["deck"]["name"], created["deck"]["state"]) == ("Goblins", "idea")
    assert [d["name"] for d in world.ok("list_decks")["decks"]] == ["Goblins"]
    assert world.ok("get_deck", id=created["deck"]["id"]) == created


def test_a_started_commander_deck_plans_its_commander(world):
    deck = world.ok("start_commander_deck",
                    commander_oracle_id=world.two["oracle_id"])["deck_id"]

    lines = world.ok("get_deck", id=deck)["lines"]

    assert [(line["zone"], line["qty"]) for line in lines] == [("commander", 1)]


def test_play_deck_gives_the_list_and_a_link_only_when_the_site_names_a_table(world, monkeypatch):
    deck = world.deck()
    world.plan(deck, world.one)

    monkeypatch.delenv("MTGC_TABLE_URL", raising=False)
    unset = world.ok("play_deck", id=deck)
    assert unset["list"].startswith(f"Deck\n1 {world.one['name']} (")
    assert unset["link"] is None

    monkeypatch.setenv("MTGC_TABLE_URL", "https://table.test/")
    linked = world.ok("play_deck", id=deck)
    assert linked["list"] == unset["list"]
    assert linked["link"].startswith("https://table.test/deck#name=")


@pytest.mark.parametrize("arguments,message", [
    ({"name": ""}, "name is required"),
    ({"name": "x", "deck_group": "nope"}, "does not exist"),
])
def test_create_deck_refusals_create_nothing(world, arguments, message):
    assert message in world.refused("create_deck", **arguments)
    assert world.ok("list_decks")["decks"] == []


@pytest.mark.parametrize("name,extra", [
    ("get_deck", {}), ("release_deck", {}), ("delete_deck", {}), ("validate_deck", {}),
    ("play_deck", {}),
    ("set_deck_lines", {"lines": []}), ("update_deck", {"name": "x"}),
    ("swap_deck_copy", {"out_copy_id": 1, "in_copy_id": 2}),
])
def test_an_unknown_deck_is_refused(world, name, extra):
    assert "deck not found" in world.refused(name, id=999, **extra)


@pytest.mark.parametrize("name,extra", [
    ("get_deck", {}), ("release_deck", {}), ("delete_deck", {}), ("validate_deck", {}),
    ("play_deck", {}),
    ("set_deck_lines", {"lines": []}), ("update_deck", {"name": "x"}),
    ("swap_deck_copy", {"out_copy_id": 1, "in_copy_id": 2}),
])
def test_another_tenants_deck_is_unknown(world, name, extra):
    deck = world.deck("Alices")
    before = world.snapshot()
    assert "deck not found" in world.refused(name, who="bobby", id=deck, **extra)
    assert world.snapshot() == before
    assert world.ok("get_deck", id=deck)["deck"]["name"] == "Alices"  # control


def test_set_deck_lines_reserves_one_copy_per_card(world):
    deck = world.deck()
    result = world.ok("set_deck_lines", id=deck,
                      lines=[world.line(world.two, 2), world.line(world.one, zone="sideboard")])
    assert result["deck"]["state"] == "constructed"
    lines = {line["printing_id"]: line for line in result["lines"]}
    two = lines[world.two["printing_id"]]
    assert (two["name"], two["zone"], two["qty"], two["finish"], two["reserved"]) == (
        world.two["name"], "mainboard", 2, "nonfoil", 2)
    assert sorted(c["copy_id"] for c in two["copies"]) == world.two["copy_ids"]
    assert set(two["copies"][0]) == {"copy_id", "printing_id", "set_code",
                                     "collector_number", "finish", "condition", "status"}
    assert (two["copies"][0]["condition"], two["copies"][0]["status"]) == ("Near Mint", "owned")
    assert {(c["condition"], c["status"]) for c in world.api("GET", f"/api/decks/{deck}/cards")} == {
        ("Near Mint", "owned")}
    assert lines[world.one["printing_id"]]["zone"] == "sideboard"


def test_one_cards_copies_split_across_its_lines_by_quantity(world):
    deck = world.deck()
    result = world.ok("set_deck_lines", id=deck, lines=[
        world.line(world.two), world.line(world.two, zone="sideboard")])
    taken = {line["zone"]: [c["copy_id"] for c in line["copies"]] for line in result["lines"]}
    assert sorted(taken["mainboard"] + taken["sideboard"]) == world.two["copy_ids"]
    zones = dict(mcp_world.query(
        world.db, "SELECT collection_id, zone FROM deck_cards WHERE deck_id = ?", (deck,)))
    assert {zone: [zones[i] for i in ids] for zone, ids in taken.items()} == {
        "mainboard": ["mainboard"], "sideboard": ["sideboard"]}


def test_each_line_gets_its_own_printing_and_a_substitute_when_it_has_none(world):
    (reprint,), = mcp_world.query(
        world.db, "SELECT printing_id FROM printings WHERE oracle_id != ? "
                  "AND finishes LIKE '%\"nonfoil\"%' LIMIT 1", (world.two["oracle_id"],))
    # Make it a second printing of the card alice holds two copies of.
    mcp_world.execute(world.db, "UPDATE printings SET oracle_id = ? WHERE printing_id = ?",
                      (world.two["oracle_id"], reprint))
    first, second = world.two["copy_ids"]
    lines = [{"printing_id": reprint, "qty": 1}, world.line(world.two)]

    # No copy of the reprint is held: its line is filled by the other printing.
    result = world.ok("set_deck_lines", id=world.deck("A"), lines=lines[:1])
    assert [(c["copy_id"], c["printing_id"]) for c in result["lines"][0]["copies"]] == [
        (first, world.two["printing_id"])]
    assert [line["printing_id"] for line in result["lines"]] == [world.two["printing_id"]]
    world.ok("release_deck", id=result["deck"]["id"])

    mcp_world.execute(world.db, "UPDATE collection SET printing_id = ? WHERE id = ?",
                      (reprint, second))
    result = world.ok("set_deck_lines", id=world.deck("B"), lines=lines)
    assert {line["printing_id"]: [c["copy_id"] for c in line["copies"]]
            for line in result["lines"]} == {reprint: [second],
                                             world.two["printing_id"]: [first]}


def test_copies_listed_on_a_deck_that_is_not_constructed_are_reserved(world):
    deck = world.deck()
    world.plan(deck, world.one)
    world.add_copies(deck, world.one["copy_ids"])
    result = world.ok("get_deck", id=deck)
    assert "unplaced" not in result
    assert [(li["printing_id"], li["qty"], li["reserved"],
             [c["copy_id"] for c in li["copies"]]) for li in result["lines"]] == [
        (world.one["printing_id"], 1, 1, world.one["copy_ids"])]
    assert world.ok("collection_summary")["reserved_copies"] == 1


def test_a_constructed_deck_with_no_plan_lists_its_copies_as_lines(world):
    deck = world.built_deck()
    world.add_copies(deck, world.one["copy_ids"])
    (line,) = world.ok("get_deck", id=deck)["lines"]
    assert {k: v for k, v in line.items() if k not in ("set_code", "collector_number",
                                                      "copies")} == {
        "printing_id": world.one["printing_id"], "name": world.one["name"],
        "zone": "mainboard", "finish": "nonfoil", "qty": 1, "reserved": 1}
    assert [c["copy_id"] for c in line["copies"]] == world.one["copy_ids"]
    assert world.ok("release_deck", id=deck)["released"] == 1
    assert world.ok("get_deck", id=deck)["lines"] == []


def test_a_copy_added_past_the_set_quantity_joins_its_line(world):
    deck = world.deck()
    result = world.ok("set_deck_lines", id=deck, lines=[world.line(world.two, 1)])
    (held,) = [c["copy_id"] for c in result["lines"][0]["copies"]]
    (surplus,) = set(world.two["copy_ids"]) - {held}
    world.add_copies(deck, [surplus])
    (line,) = world.ok("get_deck", id=deck)["lines"]
    assert (line["qty"], line["reserved"]) == (2, 2)
    assert [c["copy_id"] for c in line["copies"]] == world.two["copy_ids"]


def test_lines_are_ordered_by_name_and_their_copies_by_copy_id(world):
    deck = world.built_deck()
    # The lowest copy ids sort last by name.
    mcp_world.execute(world.db, "UPDATE cards SET name = 'Zzz' WHERE oracle_id = ?",
                      (world.two["oracle_id"],))
    for copy_id in reversed(world.two["copy_ids"]):
        world.add_copies(deck, [copy_id])
    world.add_copies(deck, world.one["copy_ids"], zone="sideboard")
    lines = world.ok("get_deck", id=deck)["lines"]
    assert [(li["name"], li["zone"], [c["copy_id"] for c in li["copies"]])
            for li in lines] == [(world.one["name"], "sideboard", world.one["copy_ids"]),
                                 ("Zzz", "mainboard", world.two["copy_ids"])]


def test_a_stale_plan_is_not_the_deck(world):
    deck = world.built_deck()
    world.plan(deck, world.other)
    world.add_copies(deck, world.one["copy_ids"])
    result = world.ok("get_deck", id=deck)
    held = len(world.one["copy_ids"])
    assert [(li["printing_id"], li["qty"], li["reserved"]) for li in result["lines"]] == [
        (world.one["printing_id"], held, held)]
    assert "unplaced" not in result


def _line_keys(lines, zone="zone", qty="qty"):
    return sorted((li["printing_id"], li["finish"], li[zone], li[qty]) for li in lines)


def _as_input(lines):
    return [{k: li[k] for k in ("printing_id", "qty", "zone", "finish")} for li in lines]


def test_set_deck_lines_and_get_deck_round_trip(world):
    deck = world.deck()
    lines = [world.line(world.two, 2, zone="mainboard", finish="nonfoil"),
             world.line(world.one, zone="sideboard", finish="nonfoil")]
    world.ok("set_deck_lines", id=deck, lines=lines)
    first = world.ok("get_deck", id=deck)
    assert set(first) == {"deck", "lines", "cards", "lines_digest"}
    assert _line_keys(first["lines"]) == _line_keys(lines)
    world.ok("set_deck_lines", id=deck, lines=_as_input(first["lines"]))
    second = world.ok("get_deck", id=deck)
    assert (second["lines"], second["lines_digest"]) == (first["lines"], first["lines_digest"])
    rows = Counter((c["printing_id"], c["finish"], c["deck_zone"])
                   for c in world.api("GET", f"/api/decks/{deck}/cards"))
    assert sorted((*key, n) for key, n in rows.items()) == _line_keys(lines)


def test_set_deck_lines_keeps_the_copy_the_deck_already_holds(world):
    deck = world.built_deck()
    higher = max(world.two["copy_ids"])
    world.add_copies(deck, [higher])
    result = world.ok("set_deck_lines", id=deck, lines=[world.line(world.two)])
    assert [c["copy_id"] for c in result["lines"][0]["copies"]] == [higher]


def test_a_held_copy_stays_when_its_line_changes_zone(world):
    deck = world.built_deck()
    higher = max(world.two["copy_ids"])
    world.add_copies(deck, [higher])
    (line,) = world.ok("set_deck_lines", id=deck,
                       lines=[world.line(world.two, zone="sideboard")])["lines"]
    assert (line["zone"], [c["copy_id"] for c in line["copies"]]) == ("sideboard", [higher])


def test_a_row_whose_copy_was_deleted_is_no_line_and_set_deck_lines_removes_it(world):
    deck = world.built_deck()
    (gone,) = world.one["copy_ids"]
    world.add_copies(deck, [gone])
    left = "SELECT collection_id FROM deck_cards WHERE deck_id = ?"
    mcp_world.execute(world.db, "UPDATE deck_cards SET collection_id = NULL "
                                "WHERE collection_id = ?", (gone,))  # a row that names no copy
    assert mcp_world.query(world.db, left, (deck,)) == [(None,)]
    assert world.ok("get_deck", id=deck)["lines"] == []
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.other)])
    assert mcp_world.query(world.db, left, (deck,)) == [(world.other["copy_ids"][0],)]


def test_one_printing_in_two_zones_keeps_each_zones_copy_and_logs_no_movement(world):
    deck = world.built_deck()
    low, high = world.two["copy_ids"]
    world.add_copies(deck, [low], zone="sideboard")
    world.add_copies(deck, [high])
    before = world.snapshot()[2:]
    world.ok("set_deck_lines", id=deck,
             lines=[world.line(world.two), world.line(world.two, zone="sideboard")])
    assert world.snapshot()[2:] == before


def test_a_substitute_line_does_not_take_the_copy_another_line_names(world):
    (reprint,), = mcp_world.query(
        world.db, "SELECT printing_id FROM printings WHERE oracle_id != ? "
                  "AND finishes LIKE '%\"nonfoil\"%' LIMIT 1", (world.two["oracle_id"],))
    mcp_world.execute(world.db, "UPDATE printings SET oracle_id = ? WHERE printing_id = ?",
                      (world.two["oracle_id"], reprint))
    low, high = world.two["copy_ids"]
    deck = world.built_deck()
    world.add_copies(deck, [low])
    # No copy of the reprint exists, and its line comes first.
    result = world.ok("set_deck_lines", id=deck, lines=[
        {"printing_id": reprint, "qty": 1, "zone": "sideboard"}, world.line(world.two)])
    assert {li["zone"]: [c["copy_id"] for c in li["copies"]] for li in result["lines"]} == {
        "mainboard": [low], "sideboard": [high]}


def test_a_held_copy_whose_printing_is_edited_is_its_new_printings_line(world):
    (reprint,), = mcp_world.query(
        world.db, "SELECT printing_id FROM printings WHERE oracle_id != ? "
                  "AND finishes LIKE '%\"nonfoil\"%' LIMIT 1", (world.two["oracle_id"],))
    mcp_world.execute(world.db, "UPDATE printings SET oracle_id = ? WHERE printing_id = ?",
                      (world.two["oracle_id"], reprint))
    deck = world.built_deck()
    higher = max(world.two["copy_ids"])
    world.add_copies(deck, [higher])
    world.api("PUT", f"/api/collection/{higher}", json={"printing_id": reprint})
    lines = world.ok("get_deck", id=deck)["lines"]
    assert [li["printing_id"] for li in lines] == [reprint]
    assert world.ok("set_deck_lines", id=deck, lines=_as_input(lines))["lines"] == lines


def test_a_foil_and_a_nonfoil_of_one_printing_are_two_lines_that_set_back(world):
    (printing,), = mcp_world.query(
        world.db, "SELECT printing_id FROM printings WHERE finishes LIKE '%\"nonfoil\"%' "
                  "AND finishes LIKE '%\"foil\"%' LIMIT 1")
    mcp_world.execute(world.db, "UPDATE printings SET oracle_id = ? WHERE printing_id = ?",
                      (world.two["oracle_id"], printing))
    nonfoil, foil = world.two["copy_ids"]
    mcp_world.execute(world.db, "UPDATE collection SET printing_id = ? WHERE id IN (?, ?)",
                      (printing, nonfoil, foil))
    mcp_world.execute(world.db, "UPDATE collection SET finish = 'foil' WHERE id = ?", (foil,))
    deck = world.built_deck()
    world.add_copies(deck, [nonfoil, foil])
    world.ok("set_deck_lines", id=deck, lines=[
        {"printing_id": printing, "qty": 1, "finish": f} for f in ("nonfoil", "foil")])
    lines = world.ok("get_deck", id=deck)["lines"]
    assert [(li["printing_id"], li["finish"], [c["copy_id"] for c in li["copies"]])
            for li in lines] == [(printing, "foil", [foil]), (printing, "nonfoil", [nonfoil])]
    assert world.ok("set_deck_lines", id=deck, lines=_as_input(lines))["lines"] == lines


def test_the_digest_follows_a_constructed_decks_copies(world):
    deck = world.built_deck()
    world.add_copies(deck, world.one["copy_ids"])
    first = world.ok("get_deck", id=deck)["lines_digest"]
    added = world.two["copy_ids"][:1]
    world.add_copies(deck, added)
    assert world.ok("get_deck", id=deck)["lines_digest"] != first
    world.api("DELETE", f"/api/decks/{deck}/cards", json={"collection_ids": added})
    assert world.ok("get_deck", id=deck)["lines_digest"] == first


def test_a_short_line_refuses_the_whole_call_and_changes_nothing(world):
    deck = world.deck()
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.other)])
    before = world.snapshot()
    text = world.refused("set_deck_lines", id=deck,
                         lines=[world.line(world.one), world.line(world.two, 3)])
    assert world.snapshot() == before
    assert world.two["name"] in text and world.two["printing_id"] in text
    assert "expected 3, found 2, short 1" in text
    assert world.one["name"] not in text


def test_one_copy_cannot_fill_two_lines(world):
    deck = world.deck()
    before = world.snapshot()
    text = world.refused("set_deck_lines", id=deck, lines=[
        world.line(world.one), world.line(world.one, zone="sideboard")])
    assert "short 1" in text
    assert world.snapshot() == before


@pytest.mark.parametrize("lines,message", [
    ([{"printing_id": "nope", "qty": 1}], "nope"),
    ([("one", {"finish": "etched-glitter"})], "etched-glitter"),
    ([("one", {}), ("one", {})], "more than one line"),
    ([("one", {}), ("one", {"finish": "nonfoil"})], "more than one line"),
])
def test_set_deck_lines_refuses_bad_lines_and_changes_nothing(world, lines, message):
    deck = world.deck()
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.other)])
    before = world.snapshot()
    resolved = [line if isinstance(line, dict)
                else world.line(getattr(world, line[0]), **line[1]) for line in lines]
    assert message in world.refused("set_deck_lines", id=deck, lines=resolved)
    assert world.snapshot() == before


def test_a_constructed_deck_accepts_its_own_lines_again(world):
    deck = world.deck()
    lines = [world.line(world.two, 2), world.line(world.one)]
    first = world.ok("set_deck_lines", id=deck, lines=lines)
    second = world.ok("set_deck_lines", id=deck, lines=lines)
    assert second["lines"] == first["lines"]


def test_a_reserved_copy_is_refused_to_a_second_deck_until_released(world):
    holder, second = world.deck("A"), world.deck("B")
    world.ok("set_deck_lines", id=holder, lines=[world.line(world.one)])
    assert "short 1" in world.refused("set_deck_lines", id=second,
                                      lines=[world.line(world.one)])
    released = world.ok("release_deck", id=holder)
    assert released["released"] == 1 and released["deck"]["state"] == "ready"
    assert world.ok("get_deck", id=holder)["lines"] == []
    world.ok("set_deck_lines", id=second, lines=[world.line(world.one)])


def test_set_deck_lines_skips_a_copy_an_idea_deck_holds(world):
    precon = world.deck("Precon")
    world.add_copies(precon, [world.two["copy_ids"][0]])
    pack = world.deck("Pack")
    result = world.ok("set_deck_lines", id=pack, lines=[world.line(world.two, 1)])
    assert [c["copy_id"] for line in result["lines"] for c in line["copies"]] == [
        world.two["copy_ids"][1]]


def test_every_reader_names_one_deck_per_copy(world):
    first, second = world.two["copy_ids"][:2]
    precon, pack = world.deck("Precon"), world.deck("Pack")
    world.add_copies(precon, [first])
    world.ok("set_deck_lines", id=pack, lines=[world.line(world.two, 1)])

    listed = world.api("GET", f"/api/collection/copies?printing_id={world.two['printing_id']}")
    rows = listed if isinstance(listed, list) else next(
        v for v in listed.values() if isinstance(v, list))
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids))
    decks = {r["id"]: r.get("deck_id") for r in rows}
    assert decks[first] == precon and decks[second] == pack

    held = {c["copy_id"]: c["deck_id"] for c in
            world.ok("get_card", printing_id=world.two["printing_id"])["copies"]}
    assert held[first] == precon and held[second] == pack
    shown = world.ok("get_deck", id=precon)["lines"]
    assert [c["copy_id"] for line in shown for c in line["copies"]] == [first]
    on_pack = world.ok("get_deck", id=pack)["lines"]
    assert [c["copy_id"] for line in on_pack for c in line["copies"]] == [second]
    found = world.ok("search_cards", q="is:decked")["results"]
    rows = [r for r in found if r["printing_id"] == world.two["printing_id"]]
    assert sum(r["qty"] for r in rows) == 2


def _rows_of(world, q):
    return [r for r in world.ok("search_cards", q=q)["results"]
            if r["printing_id"] == world.two["printing_id"]]


def test_a_row_spanning_two_decks_names_neither(world):
    first, second = world.deck("A"), world.deck("B")
    world.add_copies(first, [world.two["copy_ids"][0]])
    world.add_copies(second, [world.two["copy_ids"][1]])
    rows = _rows_of(world, "is:decked")
    assert sum(r["qty"] for r in rows) == 2
    for r in rows:
        if r["qty"] > 1:
            assert "deck_id" not in r and "deck_name" not in r


def test_a_row_part_decked_names_no_deck_and_unassigned_counts_the_free_copy(world):
    world.add_copies(world.deck("A"), [world.two["copy_ids"][0]])
    rows = _rows_of(world, "status:owned")
    assert [(r["qty"], "deck_id" in r) for r in rows] == [(2, False)]
    assert sum(r["qty"] for r in _rows_of(world, "is:unassigned")) == 1


def test_a_row_wholly_in_one_deck_or_binder_still_names_it(world):
    deck = world.deck("A")
    world.add_copies(deck, world.two["copy_ids"][:2])
    (row,) = _rows_of(world, "is:decked")
    assert (row["qty"], row["deck_id"], row["deck_name"]) == (2, deck, "A")

    binder = world.api("POST", "/api/binders", json={"name": "Shelf"})["id"]
    for copy_id in world.one["copy_ids"][:1]:
        mcp_world.execute(world.db, "UPDATE collection SET binder_id = ? WHERE id = ?",
                          (binder, copy_id))
    found = [r for r in world.ok("search_cards", q="is:bindered")["results"]
             if r["printing_id"] == world.one["printing_id"]]
    assert [(r["binder_id"], r["binder_name"]) for r in found] == [(binder, "Shelf")]


def test_box_terms_find_a_boxs_copies_every_boxed_copy_and_the_unboxed(world):
    shoebox = world.api("POST", "/api/boxes", json={"name": "Shoebox"})["id"]
    other = world.api("POST", "/api/boxes", json={"name": "Closet"})["id"]
    one, two = world.one["copy_ids"][0], world.two["copy_ids"][0]
    world.api("POST", f"/api/boxes/{shoebox}/cards", json={"collection_ids": [one]})
    world.api("POST", f"/api/boxes/{other}/cards", json={"collection_ids": [two]})

    def found(q):
        return {(r["printing_id"], r.get("box_name")) for r in world.ok("search_cards", q=q)["results"]}

    assert found('box:"Shoebox"') == {(world.one["printing_id"], "Shoebox")}
    assert found("box:*") == {(world.one["printing_id"], "Shoebox"),
                              (world.two["printing_id"], "Closet")}
    assert not any(box for _, box in found("box!=*"))
    assert world.api("GET", '/api/collection?q=box:"Shoebox"')["total"] == 1
    assert "box" in [t["canonical"] for t in world.ok("query_help")["terms"]]


def test_delete_deck_leaves_the_copy_in_the_collection(world):
    deck = world.deck()
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    assert world.ok("delete_deck", id=deck) == {"ok": True}
    assert mcp_world.query(world.db, "SELECT status FROM collection WHERE id = ?",
                           (world.one["copy_ids"][0],)) == [("owned",)]
    assert world.ok("collection_summary")["available_copies"] == 4


def test_validate_deck_checks_a_format_the_cards_know(world):
    deck = world.deck(format="Commander")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.two, 2), world.line(world.one)])
    assert world.ok("validate_deck", id=deck) == {
        "checked": True, "format": "commander", "valid": True, "problems": []}
    for card, legality in ((world.two, "restricted"), (world.one, "banned")):
        mcp_world.execute(
            world.db, "UPDATE cards SET legalities = json_set(legalities, '$.commander', ?) "
                      "WHERE oracle_id = ?", (legality, card["oracle_id"]))
    result = world.ok("validate_deck", id=deck)
    assert result["valid"] is False
    assert sorted((p["name"], p["printing_id"], p["legality"]) for p in result["problems"]) == sorted(
        [(world.two["name"], world.two["printing_id"], "restricted"),
         (world.one["name"], world.one["printing_id"], "banned")])
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.two, 1)])
    assert world.ok("validate_deck", id=deck)["valid"] is True


def test_validate_deck_checks_the_plan_of_a_deck_that_is_not_constructed(world):
    deck = world.deck(format="Commander")
    world.plan(deck, world.one)
    world.add_copies(deck, world.other["copy_ids"])  # listed, not held
    for card in (world.one, world.other):
        mcp_world.execute(
            world.db, "UPDATE cards SET legalities = json_set(legalities, '$.commander', "
                      "'banned') WHERE oracle_id = ?", (card["oracle_id"],))
    result = world.ok("validate_deck", id=deck)
    assert [p["printing_id"] for p in result["problems"]] == [world.one["printing_id"]]


@pytest.mark.parametrize("label", ["Kitchen Table", None])
def test_validate_deck_says_when_it_cannot_check_a_format(world, label):
    deck = world.deck(**({"format": label} if label else {}))
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    result = world.ok("validate_deck", id=deck)
    assert result["checked"] is False and result["reason"]
    assert result["format"] == (label.lower() if label else None)
    assert "valid" not in result


def test_update_deck_moves_a_deck_to_another_group_keeping_its_id_lines_and_copies(world):
    for group in ("Cube", "Cube retired"):
        world.ok("create_group", name=group)
    deck = world.deck("Pack 1", deck_group="Cube")
    world.ok("set_deck_lines", id=deck,
             lines=[world.line(world.two, 2), world.line(world.one)])
    before = world.ok("get_deck", id=deck)

    def rows():
        return [mcp_world.query(world.db, f"SELECT * FROM {t} ORDER BY id")
                for t in ("deck_cards", "deck_expected_cards")]

    held = rows()
    available = world.ok("collection_summary")["available_copies"]
    moved = world.ok("update_deck", id=deck, deck_group="Cube retired")
    assert moved["deck"]["id"] == before["deck"]["id"]
    assert set(moved) == set(before)
    for key in ("lines", "cards", "lines_digest"):
        assert moved[key] == before[key], key
    assert moved["deck"]["deck_group"] == "Cube retired"
    assert world.ok("get_deck", id=deck) == moved
    assert rows() == held
    assert world.ok("collection_summary")["available_copies"] == available
    assert world.ok("list_decks", group="Cube") == {"decks": []}
    assert _names(world.ok("list_decks", group="Cube retired")["decks"]) == ["Pack 1"]


def test_update_deck_changes_only_the_keys_given(world):
    world.ok("create_group", name="Cube")
    deck = world.deck("Old", format="commander", description="d", deck_group="Cube")

    def update(**changes):
        found = world.ok("update_deck", id=deck, **changes)["deck"]
        return tuple(found[k] for k in ("name", "description", "format", "deck_group"))

    assert update() == ("Old", "d", "commander", "Cube")
    assert update(name="New") == ("New", "d", "commander", "Cube")
    assert update(description=None) == ("New", None, "commander", "Cube")
    assert update(format="") == ("New", None, None, "Cube")
    assert update(deck_group=None) == ("New", None, None, None)
    assert world.ok("get_group", name="Cube")["decks"] == []


def test_update_deck_clears_with_either_null_or_an_empty_string(world):
    world.ok("create_group", name="Cube")
    deck = world.deck("D", format="commander", description="d", deck_group="Cube")
    found = world.ok("update_deck", id=deck, description="", format=None,
                     deck_group="")["deck"]
    assert (found["description"], found["format"], found["deck_group"]) == (None, None, None)


@pytest.mark.parametrize("arguments,message", [
    ({"name": ""}, "name is required"),
    ({"name": "  "}, "name is required"),
    ({"deck_group": "nope"}, "deck group 'nope' does not exist"),
    ({"colour": "red"},
     "unknown key 'colour'; update_deck takes id, name, description, format, deck_group, "
     "commander_printing_id"),
])
def test_a_refused_update_deck_changes_no_row(world, arguments, message):
    world.ok("create_group", name="Cube")
    deck = world.deck("Pack 1", deck_group="Cube")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    before = world.snapshot(), _group_rows(world)
    assert world.refused("update_deck", id=deck, **arguments) == message
    assert (world.snapshot(), _group_rows(world)) == before


def _commander(deck):
    return deck["commander_printing_id"], deck["commander_oracle_id"]


def _commander_deck(world):
    """A commander deck whose commander-to-be (``world.one``) is a mainboard line."""
    deck = world.deck("Hosts of Mordor", format="commander")
    world.ok("set_deck_lines", id=deck,
             lines=[world.line(world.one), world.line(world.two, 2)])
    return deck


def test_update_deck_sets_the_commander_from_a_mainboard_line_and_every_read_returns_it(world):
    deck = _commander_deck(world)
    before = world.ok("get_deck", id=deck)
    assert _commander(before["deck"]) == (None, None)
    expected = world.one["printing_id"], world.one["oracle_id"]

    set_ = world.ok("update_deck", id=deck, commander_printing_id=world.one["printing_id"])

    assert _commander(set_["deck"]) == expected
    assert set_["lines"] == before["lines"]
    assert world.ok("update_deck", id=deck, name=set_["deck"]["name"])["deck"][
        "commander_printing_id"] == expected[0]
    found = world.ok("get_deck", id=deck)
    assert _commander(found["deck"]) == expected
    assert found["lines"] == before["lines"]
    assert [_commander(d) for d in world.ok("list_decks")["decks"]] == [expected]
    assert _commander(world.api("GET", f"/api/decks/{deck}")) == expected
    assert [_commander(d) for d in world.api("GET", "/api/decks")] == [expected]


def test_update_deck_clears_the_commander_with_null(world):
    deck = _commander_deck(world)
    world.ok("update_deck", id=deck, commander_printing_id=world.one["printing_id"])
    cleared = world.ok("update_deck", id=deck, commander_printing_id=None)
    assert _commander(cleared["deck"]) == (None, None)


def test_update_deck_accepts_a_planned_card_as_commander(world):
    deck = world.deck(format="commander")
    world.plan(deck, world.one)
    found = world.ok("update_deck", id=deck, commander_printing_id=world.one["printing_id"])
    assert _commander(found["deck"]) == (world.one["printing_id"], world.one["oracle_id"])


def test_update_deck_takes_any_printing_of_a_card_in_the_deck_as_commander(world):
    deck = _commander_deck(world)
    (reprint,), = mcp_world.query(
        world.db, "SELECT printing_id FROM printings WHERE oracle_id != ? LIMIT 1",
        (world.one["oracle_id"],))
    mcp_world.execute(world.db, "UPDATE printings SET oracle_id = ? WHERE printing_id = ?",
                      (world.one["oracle_id"], reprint))
    found = world.ok("update_deck", id=deck, commander_printing_id=reprint)
    assert _commander(found["deck"]) == (reprint, world.one["oracle_id"])
    assert reprint not in [line["printing_id"] for line in found["lines"]]


@pytest.mark.parametrize("printing", ["other", "unknown"])
def test_a_commander_not_among_the_decks_cards_is_refused_and_changes_no_row(world, printing):
    deck = _commander_deck(world)
    printing_id = world.other["printing_id"] if printing == "other" else "no-such-printing"
    before = world.snapshot()
    assert world.refused(
        "update_deck", id=deck, name="Renamed", commander_printing_id=printing_id
    ) == f"commander_printing_id {printing_id} is not a card in this deck"
    assert world.snapshot() == before


def _precon(world, name, *cards, set_code="ltc", base_name=None):
    """Store a commander precon list naming ``cards`` as its commanders."""
    entries = []
    for card in cards:
        uuid = f"uuid-{card['printing_id']}"
        mcp_world.execute(
            world.db, "INSERT OR REPLACE INTO mtgjson_uuid_map (uuid, set_code, collector_number) "
            "SELECT ?, set_code, collector_number FROM printings WHERE printing_id = ?",
            (uuid, card["printing_id"]))
        entries.append({"uuid": uuid, "count": 1})
    mcp_world.execute(
        world.db, "INSERT INTO mtgjson_decks (set_code, name, base_name, type, deck_data) "
        "VALUES (?, ?, ?, 'Commander Deck', ?)",
        (set_code, name, base_name or name,
         json.dumps({"mainBoard": entries, "commander": entries})))


def _backfill(world):
    with closing(open_connection(world.db)) as conn:
        _migrate_v65_to_v66(conn)
        conn.commit()


def _every_read(world, deck):
    """The commander each tool and /api read of a deck gives."""
    listed = {d["id"]: d for d in world.ok("list_decks")["decks"]}[deck]
    api_listed = {d["id"]: d for d in world.api("GET", "/api/decks")}[deck]
    reads = {_commander(d) for d in (
        world.ok("get_deck", id=deck)["deck"], listed,
        world.api("GET", f"/api/decks/{deck}"), api_listed)}
    (only,) = reads
    return only


@pytest.mark.parametrize("precon_name", ["Hosts of Mordor", "The Hosts of Mordor! (LOTR)"])
def test_the_backfill_records_the_commander_the_precon_list_of_that_name_gives(world, precon_name):
    deck = _commander_deck(world)
    _precon(world, precon_name, world.one)
    assert _every_read(world, deck) == (None, None)
    zones = world.ok("get_deck", id=deck)["lines"]

    _backfill(world)

    assert _every_read(world, deck) == (world.one["printing_id"], world.one["oracle_id"])
    assert world.ok("get_deck", id=deck)["lines"] == zones


def test_a_card_put_in_the_commander_zone_is_recorded_and_never_overwritten(world):
    deck = world.deck(format="commander")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one, zone="commander")])
    expected = world.one["printing_id"], world.one["oracle_id"]
    assert _every_read(world, deck) == expected

    world.ok("set_deck_lines", id=deck, lines=[world.line(world.two, zone="commander")])
    _backfill(world)
    assert _every_read(world, deck) == expected


def test_the_commander_zone_wins_over_the_precon_list(world):
    deck = _commander_deck(world)
    _precon(world, "Hosts of Mordor", world.one)
    world.ok("move_deck_line", id=deck, printing_id=world.two["printing_id"],
             from_zone="mainboard", zone="commander")
    assert _every_read(world, deck) == (world.two["printing_id"], world.two["oracle_id"])


@pytest.mark.parametrize("sources", ["partners", "disagreeing lists", "not held", "none"])
def test_a_deck_its_sources_do_not_settle_keeps_no_commander(world, sources):
    deck = _commander_deck(world)
    if sources == "partners":
        _precon(world, "Hosts of Mordor", world.one, world.two)
    elif sources == "disagreeing lists":
        _precon(world, "Hosts of Mordor", world.one)
        _precon(world, "Hosts of Mordor", world.two, set_code="otc")
    elif sources == "not held":
        _precon(world, "Hosts of Mordor", world.other)
    _backfill(world)
    assert _every_read(world, deck) == (None, None)


def test_importing_a_precon_records_the_commander_of_the_list_imported(world):
    _precon(world, "Hosts of Mordor", world.one)
    deck = world.api("POST", "/api/precons/import",
                     json={"set_code": "ltc", "deck_name": "Hosts of Mordor"})["deck"]
    assert _commander(deck) == (world.one["printing_id"], world.one["oracle_id"])


def test_tools_list_carries_the_group_and_batch_schemas(world):
    schemas = {t["name"]: t["inputSchema"] for t in world.rpc("tools/list")["result"]["tools"]}
    expected = {
        "list_groups": (set(), set()),
        "get_group": ({"id", "name"}, set()),
        "create_group": ({"name", "description", "format"}, {"name"}),
        "update_group": ({"id", "name", "description", "format"}, {"id"}),
        "delete_group": ({"id", "decks"}, {"id", "decks"}),
        "update_deck": ({"id", "name", "description", "format", "deck_group",
                         "commander_printing_id"}, {"id"}),
        "get_cards": ({"ids"}, {"ids"}),
        "list_decks": ({"group", "q"}, set()),
    }
    for name, (properties, required) in expected.items():
        assert set(schemas[name]["properties"]) == properties, name
        assert set(schemas[name].get("required", [])) == required, name
    assert schemas["get_cards"]["properties"]["ids"]["maxItems"] == 500
    assert schemas["delete_group"]["properties"]["decks"]["enum"] == ["ungroup", "delete"]


def test_get_deck_carries_each_lines_card_and_a_digest_that_follows_the_lines(world):
    deck = world.deck()
    world.ok("set_deck_lines", id=deck,
             lines=[world.line(world.two, 2), world.line(world.one)])
    first = world.ok("get_deck", id=deck)
    assert set(first) == {"deck", "lines", "cards", "lines_digest"}
    assert first["cards"] == world.ok(
        "get_cards", ids=[line["printing_id"] for line in first["lines"]])["cards"]
    assert first["lines_digest"] == lines_digest(first["lines"], first["cards"])
    assert world.ok("get_deck", id=deck)["lines_digest"] == first["lines_digest"]
    world.ok("set_deck_lines", id=deck,
             lines=[world.line(world.two, 1), world.line(world.one)])
    assert world.ok("get_deck", id=deck)["lines_digest"] != first["lines_digest"]


def _names(decks):
    return sorted(d["name"] for d in decks)


def _group_rows(world):
    return [mcp_world.query(world.db, f"SELECT * FROM {t} ORDER BY id")
            for t in ("deck_groups", "decks", "deck_cards")]


def test_a_group_is_created_read_renamed_cleared_and_ungrouped(world):
    made = world.ok("create_group", name="Cube", description="d", format="commander")
    assert made["decks"] == []
    group = made["group"]
    assert (group["name"], group["description"], group["format"]) == ("Cube", "d", "commander")
    world.deck("Pack 1", deck_group="Cube")
    by_id = world.ok("get_group", id=group["id"])
    assert world.ok("get_group", name="Cube") == by_id
    assert _names(by_id["decks"]) == ["Pack 1"]
    for listed in (world.ok("list_decks")["decks"], world.api("GET", "/api/decks")):
        assert [d["deck_group_id"] for d in listed] == [group["id"]]
    assert world.ok("list_groups") == {"groups": [by_id["group"]]}

    renamed = world.ok("update_group", id=group["id"], name="Vintage Cube")
    assert (renamed["group"]["description"], renamed["group"]["format"]) == ("d", "commander")
    assert world.ok("get_group", name="Vintage Cube") == renamed
    assert [(d["name"], d["deck_group"]) for d in renamed["decks"]] == [
        ("Pack 1", "Vintage Cube")]

    assert world.ok("update_group", id=group["id"],
                    description=None)["group"]["description"] is None
    cleared = world.ok("update_group", id=group["id"], format="")["group"]
    assert (cleared["format"], cleared["name"]) == (None, "Vintage Cube")

    assert world.ok("delete_group", id=group["id"], decks="ungroup") == {
        "deleted": group["id"], "decks": 1, "decks_deleted": 0}
    assert world.ok("list_groups") == {"groups": []}
    assert [(d["name"], d["deck_group"], d["deck_group_id"])
            for d in world.ok("list_decks")["decks"]] == [("Pack 1", None, None)]


def test_deleting_a_group_with_its_decks_frees_their_cards(world):
    group = world.ok("create_group", name="Cube")["group"]["id"]
    deck = world.deck("Pack 1", deck_group="Cube")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    world.deck("Loose")
    assert world.ok("delete_group", id=group, decks="delete") == {
        "deleted": group, "decks": 1, "decks_deleted": 1}
    assert _names(world.ok("list_decks")["decks"]) == ["Loose"]
    assert world.ok("collection_summary")["available_copies"] == 4


@pytest.mark.parametrize("tool,arguments,message", [
    ("create_group", {"name": "Cube"}, "deck group 'Cube' already exists"),
    ("create_group", {"name": "  "}, "name is required"),
    ("create_group", {"name": ""}, "name is required"),
    ("update_group", {"id": 1, "name": "Other"}, "deck group 'Other' already exists"),
    ("update_group", {"id": 1, "name": ""}, "name is required"),
    ("update_group", {"id": 999, "name": "x"}, "not found: deck group 999"),
    ("update_group", {"id": 1, "name": "x", "colour": "red"},
     "unknown key 'colour'; update_group takes id, name, description, format"),
    ("get_group", {"id": 999}, "not found: deck group 999"),
    ("get_group", {"name": "cube"}, "not found: deck group cube"),
    ("get_group", {}, "give the group's 'id' or 'name'"),
    ("delete_group", {"id": 999, "decks": "ungroup"}, "not found: deck group 999"),
    ("delete_group", {"id": 1}, "\"ungroup\" keeps the decks, \"delete\" deletes them"),
    ("delete_group", {"id": 1, "decks": "delete_decks"},
     "\"ungroup\" keeps the decks, \"delete\" deletes them"),
])
def test_a_refused_group_call_changes_no_row(world, tool, arguments, message):
    assert world.ok("create_group", name="Cube")["group"]["id"] == 1
    world.ok("create_group", name="Other")
    world.deck("Pack 1", deck_group="Cube")
    before = _group_rows(world)
    assert message in world.refused(tool, **arguments)
    assert _group_rows(world) == before


def test_list_decks_filters_to_exactly_one_groups_decks(world):
    for group in ("Cube", "Cube 2"):
        world.ok("create_group", name=group)
    world.deck("A", deck_group="Cube")
    world.deck("B", deck_group="Cube 2")
    world.deck("C")
    assert _names(world.ok("list_decks", group="Cube")["decks"]) == ["A"]
    assert world.ok("list_decks", group="cube") == {"decks": []}
    assert _names(world.ok("list_decks")["decks"]) == ["A", "B", "C"]


def _coloured_plan(world, deck, **pips):
    """Plan one card per pip, e.g. R=6 plans six red cards."""
    for colour, count in pips.items():
        for n in range(count):
            key = f"q{deck}{colour}{n}"
            mcp_world.execute(
                world.db, "INSERT INTO cards (oracle_id, name, type_line, colors) "
                          "VALUES (?, ?, 'Creature', ?)", (key, key, f'["{colour}"]'))
            mcp_world.execute(
                world.db, "INSERT INTO printings (printing_id, oracle_id, set_code, "
                          "collector_number, finishes) VALUES (?, ?, 'zqd', ?, '[\"nonfoil\"]')",
                (key, key, key))
            world.plan(deck, {"printing_id": key})


def _searchable_decks(world):
    mcp_world.execute(world.db, "INSERT INTO sets (set_code, set_name) VALUES ('zqd', 'Q')")
    world.ok("create_group", name="Cube Night")
    alpha = world.deck("Alpha Burn", format="commander", description="fast red aggro",
                       deck_group="Cube Night")
    # One blue pip in seven is a splash; one black pip in six is a main colour.
    _coloured_plan(world, alpha, R=6, U=1)
    bravo = world.deck("Bravo Knights", format="modern")
    _coloured_plan(world, bravo, W=5, B=1)
    mcp_world.execute(
        world.db, "UPDATE decks SET origin_theme = 'Angel Host', origin_set_code = 'j25', "
                  "is_precon = 1, state_id = 2 WHERE id = ?", (bravo,))
    charlie = world.built_deck("Charlie Shell")
    world.add_copies(charlie, world.one["copy_ids"][:1])
    mcp_world.execute(
        world.db, "UPDATE cards SET colors = '[]' WHERE oracle_id = "
                  "(SELECT oracle_id FROM printings WHERE printing_id = ?)",
        (world.one["printing_id"],))
    cube = world.ok("create_cube", name="Vintage Stew")["cube"]["id"]
    world.ok("add_cube_packs", id=cube, deck_ids=[charlie])


def test_list_decks_returns_only_the_decks_a_query_matches(world):
    _searchable_decks(world)
    every = ["Alpha Burn", "Bravo Knights", "Charlie Shell"]
    a, b, c = every
    for q, expected in (
        ("", every), ("   ", every),
        ("KNIGHTS", [b]), ("aggro", [a]), ("angel", [b]), ('"red aggro"', [a]),
        ('"aggro red"', []),
        ("f:commander", [a]), ("format:mod", [b]), ("f=modern", [b]), ("f:none", [c]),
        ('f:"commander"', [a]),
        ("state:idea", [a]), ("state:con", [c]),
        ("c:r", [a]), ("c:u", []), ("c:wb", [b]), ("c:b", [b]), ("c:wr", []), ("c:c", [c]),
        ('group:"cube ni"', [a]), ("cube:stew", [c]), ("s:J25", [b]), ("s:j2", []),
        ("is:precon", [b]), ("is:custom", [a, c]), ("is:grouped", [a, c]),
        ("is:empty", [a, b]), ("is:idea", [a]), ("is:ready", [b]), ("is:constructed", [c]),
        ("-is:precon", [a, c]), ('-"red aggro"', [b, c]), ("-f:commander", [b, c]),
        ("is:custom c:c", [c]), ("alpha knights", []),
        ("is:foil", []), ("name:alpha", []),
    ):
        assert _names(world.ok("list_decks", q=q)["decks"]) == expected, q
    assert _names(world.ok("list_decks", group="Cube Night", q="is:custom")["decks"]) == [a]
    assert world.ok("list_decks", group="Cube Night", q="is:precon") == {"decks": []}
    listed = world.ok("list_decks")["decks"]
    assert world.ok("list_decks", q="f:commander")["decks"] == listed[:1]


def test_one_tenants_groups_are_unknown_to_another(world):
    # An id alice does not use, so a lookup that crossed tenants would find it.
    for name in ("filler", "Bobbys"):
        theirs = world.ok("create_group", who="bobby", name=name)["group"]["id"]
    world.ok("create_deck", who="bobby", name="Bobby deck", deck_group="Bobbys")
    assert world.ok("list_groups") == {"groups": []}
    assert world.refused("get_group", id=theirs) == f"not found: deck group {theirs}"
    assert "not found" in world.refused("get_group", name="Bobbys")
    assert world.ok("list_decks", group="Bobbys") == {"decks": []}
    assert _names(world.ok("get_group", who="bobby", id=theirs)["decks"]) == ["Bobby deck"]


def _movements(world):
    return mcp_world.query(
        world.db, "SELECT collection_id, from_deck_id, to_deck_id, from_binder_id, "
                  "from_zone, to_zone, note FROM movement_log WHERE note LIKE '%swap_deck_copy' "
                  "ORDER BY id")


def _deck_lines(world, deck):
    return sorted((li["printing_id"], li["zone"], li["qty"])
                  for li in world.ok("get_deck", id=deck)["lines"])


def test_swap_deck_copy_exchanges_two_decks_copies(world):
    low, high = sorted(world.two["copy_ids"])
    a, b = world.deck("A"), world.deck("B")
    world.ok("set_deck_lines", id=a, lines=[world.line(world.two)])
    world.ok("set_deck_lines", id=b, lines=[world.line(world.two)])
    assert [c["copy_id"] for li in world.ok("get_deck", id=a)["lines"]
            for c in li["copies"]] == [low]
    lines_a, lines_b = _deck_lines(world, a), _deck_lines(world, b)
    summary = world.ok("collection_summary")
    result = world.ok("swap_deck_copy", id=a, out_copy_id=low, in_copy_id=high)
    assert [c["copy_id"] for li in result["lines"] for c in li["copies"]] == [high]
    assert [c["copy_id"] for li in world.ok("get_deck", id=b)["lines"]
            for c in li["copies"]] == [low]
    assert (_deck_lines(world, a), _deck_lines(world, b)) == (lines_a, lines_b)
    assert world.ok("collection_summary") == summary
    assert _movements(world) == [
        (low, a, b, None, "mainboard", "mainboard", "swapped out by swap_deck_copy"),
        (high, b, a, None, "mainboard", "mainboard", "swapped in by swap_deck_copy")]


def test_swap_deck_copy_puts_another_printing_on_the_line_and_frees_the_old_copy(world):
    (reprint,), = mcp_world.query(
        world.db, "SELECT printing_id FROM printings WHERE oracle_id != ? "
                  "AND finishes LIKE '%\"nonfoil\"%' LIMIT 1", (world.two["oracle_id"],))
    mcp_world.execute(world.db, "UPDATE printings SET oracle_id = ? WHERE printing_id = ?",
                      (world.two["oracle_id"], reprint))
    low, high = sorted(world.two["copy_ids"])
    mcp_world.execute(world.db, "UPDATE collection SET printing_id = ? WHERE id = ?",
                      (reprint, high))
    deck = world.deck()
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.two)])
    result = world.ok("swap_deck_copy", id=deck, out_copy_id=low, in_copy_id=high)
    assert [(li["printing_id"], li["qty"]) for li in result["lines"]] == [(reprint, 1)]
    copies = {c["copy_id"]: c for c in world.ok(
        "get_card", printing_id=world.two["printing_id"])["copies"]}
    assert (copies[low]["reserved"], copies[low]["deck_id"]) == (False, None)


def test_swap_deck_copy_takes_a_binder_copy_out_of_its_binder(world):
    low, high = sorted(world.two["copy_ids"])
    deck = world.deck()
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.two)])
    mcp_world.execute(world.db, "INSERT INTO binders (id, name, created_at, updated_at) "
                                "VALUES (1, 'b', 'now', 'now')")
    mcp_world.execute(world.db, "UPDATE collection SET binder_id = 1 WHERE id = ?", (high,))
    world.ok("swap_deck_copy", id=deck, out_copy_id=low, in_copy_id=high)
    assert mcp_world.query(world.db, "SELECT binder_id FROM collection WHERE id = ?",
                           (high,)) == [(None,)]
    assert _movements(world)[-1][:4] == (high, None, deck, 1)


def _refusal_cases(world):
    low, high = sorted(world.two["copy_ids"])
    other = world.one["copy_ids"][0]
    return {
        "unknown": (low, 999999, "copy not found"),
        "out-not-in-deck": (high, low, "not in deck"),
        "out-on-planned-deck": ("planned", low, "not in deck"),
        "in-not-owned": (low, "lost", "not owned"),
        "in-already-in-deck": (low, "same", "already in deck"),
        "other-card": (low, other, "same card"),
    }


@pytest.mark.parametrize("case", ["unknown", "out-not-in-deck", "out-on-planned-deck",
                                  "in-not-owned", "in-already-in-deck", "other-card"])
def test_swap_deck_copy_refusals_change_nothing(world, case):
    low, high = sorted(world.two["copy_ids"])
    deck = world.deck()
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.two)])
    out, into, message = _refusal_cases(world)[case]
    if out == "planned":
        planned = world.deck("Planned")
        world.plan(planned, world.two)
        world.add_copies(planned, [high])
        out, into = high, low
    if into == "lost":
        world.ok("set_copy_status", copy_id=high, status="lost")
        into = high
    if into == "same":
        world.ok("set_deck_lines", id=deck, lines=[world.line(world.two, 2)])
        out, into = low, high
    before = world.snapshot()
    assert message in world.refused("swap_deck_copy", id=deck, out_copy_id=out, in_copy_id=into)
    assert world.snapshot() == before


def test_swap_deck_copy_keeps_each_decks_own_zone(world):
    low, high = sorted(world.two["copy_ids"])
    a, b = world.deck("A"), world.deck("B")
    world.ok("set_deck_lines", id=a, lines=[world.line(world.two, zone="sideboard")])
    world.ok("set_deck_lines", id=b, lines=[world.line(world.two)])
    world.ok("swap_deck_copy", id=a, out_copy_id=low, in_copy_id=high)
    assert [(li["zone"], li["copies"][0]["copy_id"]) for li in world.ok("get_deck", id=a)["lines"]
            ] == [("sideboard", high)]
    assert [(li["zone"], li["copies"][0]["copy_id"]) for li in world.ok("get_deck", id=b)["lines"]
            ] == [("mainboard", low)]
    assert [m[4:6] for m in _movements(world)] == [("sideboard", "mainboard"),
                                                   ("mainboard", "sideboard")]


def test_swap_deck_copy_bumps_both_decks_and_leaves_a_planned_decks_row(world):
    low, high = sorted(world.two["copy_ids"])
    a, b, planned = world.deck("A"), world.deck("B"), world.deck("Planned")
    world.ok("set_deck_lines", id=a, lines=[world.line(world.two)])
    world.ok("set_deck_lines", id=b, lines=[world.line(world.two)])
    spare = world.one["copy_ids"][0]
    mcp_world.execute(world.db, "INSERT INTO deck_cards (deck_id, collection_id, printing_id, "
                      "zone) SELECT ?, id, printing_id, 'mainboard' FROM collection WHERE id = ?",
                      (planned, spare))
    mcp_world.execute(world.db, "UPDATE decks SET updated_at = 'then'")
    world.ok("swap_deck_copy", id=a, out_copy_id=low, in_copy_id=high)
    stamps = dict(mcp_world.query(world.db, "SELECT id, updated_at FROM decks"))
    assert stamps[a] != "then" and stamps[b] != "then" and stamps[planned] == "then"
    assert mcp_world.query(world.db, "SELECT collection_id FROM deck_cards WHERE deck_id = ?",
                           (planned,)) == [(spare,)]
    assert dict(mcp_world.query(world.db, "SELECT collection_id, deck_id FROM deck_cards "
                                "WHERE collection_id IN (?, ?)", (low, high))) == {low: b, high: a}


def test_swap_deck_copy_does_not_find_another_tenants_copies(world):
    deck = world.ok("create_deck", who="bobby", name="Bobs")["deck"]["id"]
    before = world.snapshot()
    low, high = sorted(world.two["copy_ids"])
    assert "copy not found" in world.refused(
        "swap_deck_copy", who="bobby", id=deck, out_copy_id=low, in_copy_id=high)
    assert world.snapshot() == before


def _held_ids(world, deck):
    return {c["copy_id"]: line["zone"]
            for line in world.ok("get_deck", id=deck)["lines"] for c in line["copies"]}


def test_a_named_copy_is_added_to_a_deck_moved_to_another_and_removed(world):
    first, second = world.built_deck("First"), world.deck("Second")
    copy_id = world.two["copy_ids"][1]
    added = world.ok("add_deck_copies", id=first, copy_ids=[copy_id], zone="sideboard")
    assert [c["copy_id"] for li in added["lines"] for c in li["copies"]] == [copy_id]
    assert _held_ids(world, first) == {copy_id: "sideboard"}

    world.ok("move_deck_copies", id=second, copy_ids=[copy_id])
    assert _held_ids(world, first) == {}
    assert _held_ids(world, second) == {copy_id: "mainboard"}

    assert world.ok("remove_deck_copies", id=second, copy_ids=[copy_id])["removed"] == 1
    assert _held_ids(world, second) == {}
    assert _copy(world, world.two, copy_id)["reserved"] is False


def test_a_card_is_added_to_a_deck_by_name_as_the_pages_add_box_does(world):
    deck = world.deck()
    name = world.ok("get_card", printing_id=world.one["printing_id"])["name"]
    added = world.ok("add_deck_card", id=deck, name=name)
    assert (added["name"], added["copy_id"]) == (name, None)
    assert [line["qty"] for line in added["lines"]] == [1]

    text = world.refused("add_deck_card", id=deck, name="No Such Card")
    r = _page(world, "POST", f"/api/decks/{deck}/cards/by-name", json={"name": "No Such Card"})
    assert (r.status_code, r.json()) == (409, {"error": text})


def test_move_deck_copies_takes_a_copy_out_of_its_binder(world):
    copy_id = world.one["copy_ids"][0]
    binder = world.api("POST", "/api/binders", json={"name": "Shelf"})["id"]
    mcp_world.execute(world.db, "UPDATE collection SET binder_id = ? WHERE id = ?",
                      (binder, copy_id))
    deck = world.deck()
    assert "already assigned" in world.refused("add_deck_copies", id=deck, copy_ids=[copy_id])
    world.ok("move_deck_copies", id=deck, copy_ids=[copy_id])
    assert _copy(world, world.one, copy_id)["binder_id"] is None


@pytest.mark.parametrize("tool,route", [
    ("add_deck_copies", "cards"), ("move_deck_copies", "cards/move"),
])
def test_a_cubes_copy_an_unknown_copy_and_an_unknown_deck_are_refused(world, tool, route):
    _hold_by_cube(world)
    held, free = world.one["copy_ids"][0], world.two["copy_ids"][0]
    deck = world.built_deck()
    before = world.snapshot()

    def refused(deck_id, ids):
        text = world.refused(tool, id=deck_id, copy_ids=ids)
        r = _page(world, "POST", f"/api/decks/{deck_id}/{route}",
                  json={"collection_ids": ids})
        assert (r.status_code, r.json()) == (409, {"error": text})
        return text

    assert "copy is held by a cube" in refused(deck, [free, held])
    assert "copy not found" in refused(deck, [free, 99999])
    assert refused(99999, [free]) == "deck not found"
    assert world.snapshot() == before


def test_remove_deck_copies_refuses_an_unknown_deck_and_passes_over_copies_not_in_it(world):
    copy_id = world.one["copy_ids"][0]
    assert world.refused("remove_deck_copies", id=99999, copy_ids=[copy_id]) == "deck not found"
    r = _page(world, "DELETE", "/api/decks/99999/cards", json={"collection_ids": [copy_id]})
    assert (r.status_code, r.json()) == (409, {"error": "deck not found"})
    assert world.ok("remove_deck_copies", id=world.deck(), copy_ids=[copy_id])["removed"] == 0


# ── move_deck_line and POST /api/decks/:id/lines/move ───────────────────────


@pytest.fixture(params=["tool", "route"])
def how(request):
    return request.param


def _move(world, how, deck, printing_id, from_zone="mainboard", zone="sideboard", **extra):
    arguments = {"printing_id": printing_id, "from_zone": from_zone, "zone": zone, **extra}
    if how == "tool":
        world.ok("move_deck_line", id=deck, **arguments)
        return None
    r = _page(world, "POST", f"/api/decks/{deck}/lines/move", json=arguments)
    assert r.status_code == 200, r.text
    return r.json()


def _refused_move(world, how, deck, arguments, status):
    before = world.snapshot()
    if how == "tool":
        message = world.refused("move_deck_line", id=deck, **arguments)
    else:
        r = _page(world, "POST", f"/api/decks/{deck}/lines/move", json=arguments)
        assert r.status_code == status, r.text
        message = r.json()["error"]
    assert world.snapshot() == before
    return message


def _printings(world, card):
    """(A, B): two printings of ``card``, both offered in nonfoil, A sorting first."""
    (other,), = mcp_world.query(
        world.db, "SELECT printing_id FROM printings WHERE oracle_id NOT IN (?, ?, ?) "
                  "AND finishes LIKE '%\"nonfoil\"%' AND finishes LIKE '%\"foil\"%' LIMIT 1",
        tuple(mcp_world._oracle(world, c) for c in (world.two, world.one, world.other)))
    mcp_world.execute(world.db, "UPDATE printings SET oracle_id = ? WHERE printing_id = ?",
                      (card["oracle_id"], other))
    return tuple(sorted((card["printing_id"], other)))


def _new_copies(world, printing_id, count, status="owned", finish="nonfoil"):
    conn = open_connection(world.db, wal=False)
    try:
        repo = CollectionRepository(conn)
        ids = [repo.add(CollectionEntry(id=None, printing_id=printing_id, finish=finish,
                                        status=status, source="test"))
               for _ in range(count)]
        conn.commit()
    finally:
        conn.close()
    return ids


def _plan_row(world, deck, printing_id, qty, zone="mainboard", finish="nonfoil"):
    mcp_world.execute(
        world.db, "INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity, finish) "
                  "VALUES (?, ?, ?, ?, ?)", (deck, printing_id, zone, qty, finish))


def _plan_rows(world, deck):
    return sorted(mcp_world.query(
        world.db, "SELECT printing_id, zone, quantity, finish FROM deck_expected_cards "
                  "WHERE deck_id = ?", (deck,)))


def _zones(world, deck):
    return dict(mcp_world.query(
        world.db, "SELECT collection_id, zone FROM deck_cards WHERE deck_id = ? "
                  "AND collection_id IS NOT NULL", (deck,)))


def _counts(world, deck):
    plan = world.api("GET", f"/api/deck-builder/{deck}")["plan"]
    return ({line["zone"]: (line["qty"], line["counts"]["held"], line["counts"]["short"])
             for line in plan["lines"]},
            [(c["copy_id"], c["zone"]) for c in plan["not_on_list"]])


def test_a_planned_line_of_an_idea_deck_moves_its_row_alone(world, how):
    deck = world.deck()
    _plan_row(world, deck, world.two["printing_id"], 2)
    _plan_row(world, deck, world.one["printing_id"], 1)
    result = _move(world, how, deck, world.two["printing_id"])
    if how == "route":
        assert result == {"ok": True, "planned": 2, "copies": 0}
    assert _plan_rows(world, deck) == sorted([
        (world.two["printing_id"], "sideboard", 2, "nonfoil"),
        (world.one["printing_id"], "mainboard", 1, "nonfoil")])


@pytest.mark.parametrize("finishes", [
    ("nonfoil", "nonfoil"), (None, "nonfoil"), ("nonfoil", None)])
def test_a_line_moved_onto_a_planned_printing_adds_the_quantities(world, how, finishes):
    deck = world.deck()
    pid = world.two["printing_id"]
    _plan_row(world, deck, pid, 3, finish=finishes[0])
    _plan_row(world, deck, pid, 1, zone="sideboard", finish=finishes[1])
    _move(world, how, deck, pid)
    assert _plan_rows(world, deck) == [(pid, "sideboard", 4, "nonfoil")]


def test_a_line_of_a_deck_with_no_plan_moves_its_copies_and_logs_each(world, how):
    deck = world.built_deck()
    world.add_copies(deck, world.two["copy_ids"])
    world.add_copies(deck, world.one["copy_ids"])
    log = "SELECT collection_id, from_deck_id, to_deck_id, from_zone, to_zone " \
          "FROM movement_log ORDER BY id"
    before = mcp_world.query(world.db, log)
    result = _move(world, how, deck, world.two["printing_id"])
    if how == "route":
        assert result == {"ok": True, "planned": 0, "copies": 2}
    assert _zones(world, deck) == {
        **{i: "sideboard" for i in world.two["copy_ids"]},
        **{i: "mainboard" for i in world.one["copy_ids"]}}
    assert sorted(mcp_world.query(world.db, log)[len(before):]) == [
        (i, deck, deck, "mainboard", "sideboard") for i in sorted(world.two["copy_ids"])]


@pytest.mark.parametrize("held_printing", ["planned", "another"])
def test_a_planned_and_held_line_moves_with_one_call(world, how, held_printing):
    a, b = _printings(world, world.two)
    deck = world.built_deck()
    _plan_row(world, deck, a, 2)
    ids = _new_copies(world, a if held_printing == "planned" else b, 2)
    world.add_copies(deck, ids)
    assert _counts(world, deck) == ({"mainboard": (2, 2, 0)}, [])
    _move(world, how, deck, a if held_printing == "planned" else b)
    assert _counts(world, deck) == ({"sideboard": (2, 2, 0)}, [])
    assert _zones(world, deck) == {i: "sideboard" for i in ids}


@pytest.mark.parametrize("moved", ["a", "b"])
def test_a_planned_row_two_lines_share_splits_between_them(world, how, moved):
    a, b = _printings(world, world.two)
    deck = world.built_deck()
    _plan_row(world, deck, a, 8)
    of_a, of_b = _new_copies(world, a, 4), _new_copies(world, b, 4)
    world.add_copies(deck, of_a + of_b)
    going, staying = (of_a, of_b) if moved == "a" else (of_b, of_a)
    _move(world, how, deck, a if moved == "a" else b)
    assert _plan_rows(world, deck) == [(a, "mainboard", 4, "nonfoil"),
                                       (a, "sideboard", 4, "nonfoil")]
    assert _zones(world, deck) == {**{i: "sideboard" for i in going},
                                   **{i: "mainboard" for i in staying}}
    assert _counts(world, deck) == ({"mainboard": (4, 4, 0), "sideboard": (4, 4, 0)}, [])


@pytest.mark.parametrize("moved", ["a", "b"])
def test_a_not_on_list_line_and_a_listed_line_move_apart(world, how, moved):
    a, b = _printings(world, world.two)
    deck = world.built_deck()
    _plan_row(world, deck, a, 8)
    of_a, (of_b,) = _new_copies(world, a, 8), _new_copies(world, b, 1)
    world.add_copies(deck, of_a + [of_b])
    # held counts every copy in the zone, the one past the plan included.
    assert _counts(world, deck) == ({"mainboard": (8, 9, 0)}, [(of_b, "mainboard")])
    expected = world.api("GET", f"/api/decks/{deck}/expected")
    if moved == "b":
        result = _move(world, how, deck, b, not_on_list=True)
        if how == "route":
            assert result == {"ok": True, "planned": 0, "copies": 1}
        assert world.api("GET", f"/api/decks/{deck}/expected") == expected
        assert _counts(world, deck) == ({"mainboard": (8, 8, 0)}, [(of_b, "sideboard")])
        assert _zones(world, deck)[of_b] == "sideboard"
    else:
        _move(world, how, deck, a)
        assert _plan_rows(world, deck) == [(a, "sideboard", 8, "nonfoil")]
        assert _zones(world, deck) == {**{i: "sideboard" for i in of_a}, of_b: "mainboard"}
        assert _counts(world, deck) == ({"sideboard": (8, 8, 0)}, [(of_b, "mainboard")])


@pytest.mark.parametrize("moved,expected", [
    ("b", {"mainboard": (5, 3, 2), "sideboard": (3, 3, 0)}),
    ("a", {"mainboard": (3, 3, 0), "sideboard": (5, 3, 2)}),
])
def test_a_shortfall_goes_with_one_line(world, how, moved, expected):
    a, b = _printings(world, world.two)
    deck = world.built_deck()
    _plan_row(world, deck, a, 8)
    world.add_copies(deck, _new_copies(world, a, 3) + _new_copies(world, b, 3))
    _move(world, how, deck, a if moved == "a" else b)
    assert _counts(world, deck) == (expected, [])


def test_a_shortfall_goes_with_the_planned_printings_line_though_it_sorts_later(world, how):
    a, b = _printings(world, world.two)
    deck = world.built_deck()
    _plan_row(world, deck, b, 4)
    world.add_copies(deck, _new_copies(world, a, 1) + _new_copies(world, b, 1))
    _move(world, how, deck, b)
    assert _plan_rows(world, deck) == [(b, "mainboard", 1, "nonfoil"),
                                       (b, "sideboard", 3, "nonfoil")]
    assert _counts(world, deck) == ({"mainboard": (1, 1, 0), "sideboard": (3, 1, 2)}, [])


def test_an_ordered_copy_of_an_unplanned_card_is_not_on_list(world, how):
    deck = world.built_deck()
    _plan_row(world, deck, world.one["printing_id"], 1)
    pid = world.two["printing_id"]
    ids = _new_copies(world, pid, 1, status="ordered")
    world.add_copies(deck, ids)
    before = _plan_rows(world, deck)
    assert "no line" in _refused_move(world, how, deck, {
        "printing_id": pid, "from_zone": "mainboard", "zone": "sideboard"}, 409)
    _move(world, how, deck, pid, not_on_list=True)
    assert _plan_rows(world, deck) == before
    assert _zones(world, deck) == {ids[0]: "sideboard"}


def test_an_ordered_copy_that_fills_nothing_goes_with_its_line(world, how):
    a, b = _printings(world, world.two)
    deck = world.built_deck()
    _plan_row(world, deck, a, 2)
    of_a, (of_b,) = _new_copies(world, a, 2), _new_copies(world, b, 1, status="ordered")
    world.add_copies(deck, of_a + [of_b])
    before = _plan_rows(world, deck)
    result = _move(world, how, deck, b)
    if how == "route":
        assert result == {"ok": True, "planned": 0, "copies": 1}
    assert _plan_rows(world, deck) == before
    assert _zones(world, deck) == {**{i: "mainboard" for i in of_a}, of_b: "sideboard"}


def test_an_ordered_copy_takes_the_part_of_the_plan_it_fills(world, how):
    a, b = _printings(world, world.two)
    deck = world.built_deck()
    _plan_row(world, deck, a, 4)
    of_a, (of_b,) = _new_copies(world, a, 3), _new_copies(world, b, 1, status="ordered")
    world.add_copies(deck, of_a + [of_b])
    result = _move(world, how, deck, b)
    if how == "route":
        assert result == {"ok": True, "planned": 1, "copies": 1}
    assert _plan_rows(world, deck) == [(a, "mainboard", 3, "nonfoil"),
                                       (a, "sideboard", 1, "nonfoil")]
    assert _zones(world, deck) == {**{i: "mainboard" for i in of_a}, of_b: "sideboard"}
    assert _counts(world, deck)[0]["mainboard"] == (3, 3, 0)


def test_two_planned_printings_leave_no_line_short(world, how):
    a, b = _printings(world, world.two)
    deck = world.built_deck()
    _plan_row(world, deck, a, 6)
    _plan_row(world, deck, b, 2)
    world.add_copies(deck, _new_copies(world, a, 4) + _new_copies(world, b, 4))
    _move(world, how, deck, b)
    assert _plan_rows(world, deck) == sorted([
        (a, "mainboard", 4, "nonfoil"), (a, "sideboard", 2, "nonfoil"),
        (b, "sideboard", 2, "nonfoil")])
    assert _counts(world, deck) == ({"mainboard": (4, 4, 0), "sideboard": (4, 4, 0)}, [])


def test_a_planned_card_with_no_copy_takes_all_of_its_plan(world, how):
    a, b = _printings(world, world.two)
    deck = world.built_deck()
    _plan_row(world, deck, a, 6)
    _plan_row(world, deck, b, 2)
    _move(world, how, deck, b)
    assert _plan_rows(world, deck) == sorted([
        (a, "sideboard", 6, "nonfoil"), (b, "sideboard", 2, "nonfoil")])


def test_a_ready_decks_line_takes_its_own_row_and_its_copies(world, how):
    a, c = world.two["printing_id"], world.one["printing_id"]
    deck = world.deck()
    mcp_world.execute(world.db, "UPDATE decks SET state_id = 2 WHERE id = ?", (deck,))
    assert world.ok("get_deck", id=deck)["deck"]["state"] == "ready"
    _plan_row(world, deck, a, 4)
    _plan_row(world, deck, c, 4)
    ids = _new_copies(world, a, 3)
    world.add_copies(deck, ids)
    _move(world, how, deck, a)
    assert _plan_rows(world, deck) == sorted([
        (a, "sideboard", 4, "nonfoil"), (c, "mainboard", 4, "nonfoil")])
    assert _zones(world, deck) == {i: "sideboard" for i in ids}


@pytest.mark.parametrize("held,moved_zone", [("a", "sideboard"), ("ab", "mainboard")])
def test_a_row_naming_no_copy_moves_only_with_the_whole_planned_row(world, how, held, moved_zone):
    a, b = _printings(world, world.two)
    deck = world.built_deck()
    _plan_row(world, deck, a, 2)
    world.add_copies(deck, [i for p in held for i in _new_copies(world, {"a": a, "b": b}[p], 1)])
    mcp_world.execute(world.db, "INSERT INTO deck_cards (deck_id, printing_id, zone, quantity) "
                                "VALUES (?, ?, 'mainboard', 2)", (deck, a))
    # With b held too, a's line takes only the one copy a fills; alone it takes all 2.
    _move(world, how, deck, a)
    assert mcp_world.query(world.db, "SELECT zone FROM deck_cards WHERE deck_id = ? "
                           "AND collection_id IS NULL", (deck,)) == [(moved_zone,)]


def test_a_zone_planning_another_finish_refuses_and_changes_nothing(world, how):
    pid = _printings(world, world.two)[0]
    mcp_world.execute(
        world.db, "UPDATE printings SET finishes = '[\"nonfoil\", \"foil\"]' "
                  "WHERE printing_id = ?", (pid,))
    deck = world.built_deck()
    _plan_row(world, deck, pid, 1)
    _plan_row(world, deck, pid, 1, zone="sideboard", finish="foil")
    world.add_copies(deck, _new_copies(world, pid, 1))
    message = _refused_move(world, how, deck, {
        "printing_id": pid, "from_zone": "mainboard", "zone": "sideboard"}, 409)
    assert message == (
        f"{world.two['name']} is planned nonfoil in the mainboard and foil in the sideboard; "
        "a zone plans one finish of a printing. Remove one of the two lines, then move "
        "the other.")


@pytest.mark.parametrize("change,status,message", [
    ({"from_zone": "commander"}, 409, "no line"),
    ({"printing_id": "nope"}, 409, "no line"),
    ({"not_on_list": True}, 409, 'no "not on list" line'),
    ({"deck": 99999}, 409, "deck not found"),
    ({"zone": "maybe"}, 400, "mainboard, sideboard or commander"),
    ({"from_zone": "maybe"}, 400, "mainboard, sideboard or commander"),
    ({"zone": "mainboard"}, 400, "differ"),
    ({"printing_id": None}, 400, "printing_id is required"),
])
def test_a_refused_line_move_changes_nothing(world, how, change, status, message):
    deck = world.built_deck()
    _plan_row(world, deck, world.two["printing_id"], 2)
    world.add_copies(deck, world.two["copy_ids"])
    arguments = {"printing_id": world.two["printing_id"], "from_zone": "mainboard",
                 "zone": "sideboard", **change}
    target = arguments.pop("deck", deck)
    if arguments["printing_id"] is None:
        del arguments["printing_id"]
    assert message in _refused_move(world, how, target, arguments, status)


@pytest.mark.parametrize("from_zone,zone", [
    ("mainboard", "commander"), ("commander", "mainboard")])
def test_a_line_move_leaves_the_recorded_commander(world, how, from_zone, zone):
    deck = world.deck()
    _plan_row(world, deck, world.two["printing_id"], 1, zone=from_zone)
    mcp_world.execute(
        world.db, "UPDATE decks SET commander_printing_id = ?, commander_oracle_id = ? "
                  "WHERE id = ?", (world.one["printing_id"], world.one["oracle_id"], deck))
    _move(world, how, deck, world.two["printing_id"], from_zone, zone)
    assert mcp_world.query(
        world.db, "SELECT commander_printing_id, commander_oracle_id FROM decks WHERE id = ?",
        (deck,)) == [(world.one["printing_id"], world.one["oracle_id"])]


def test_the_release_route_answers_as_release_deck_does(world):
    answers = []
    for release in (lambda deck: world.api("POST", f"/api/decks/{deck}/release"),
                    lambda deck: world.ok("release_deck", id=deck)):
        deck = world.deck("Pack")
        world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
        answer = release(deck)
        assert world.ok("get_deck", id=deck)["lines"] == []
        for key in ("id", "created_at", "updated_at"):
            answer["deck"].pop(key)
        answers.append(answer)
        world.ok("delete_deck", id=deck)
    assert answers[0] == answers[1]
    assert (answers[0]["released"], answers[0]["deck"]["state"]) == (1, "ready")


def test_the_validate_route_answers_as_validate_deck_does(world):
    deck = world.deck(format="Commander")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    mcp_world.execute(
        world.db, "UPDATE cards SET legalities = json_set(legalities, '$.commander', 'banned') "
                  "WHERE oracle_id = ?", (world.one["oracle_id"],))
    answer = world.api("GET", f"/api/decks/{deck}/validate")
    assert answer == world.ok("validate_deck", id=deck)
    assert answer["valid"] is False


@pytest.mark.parametrize("method,path", [("POST", "release"), ("GET", "validate")])
def test_the_release_and_validate_routes_refuse_an_unknown_deck(world, method, path):
    response = world.client.request(
        method, f"/api/decks/999/{path}",
        headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert (response.status_code, response.json()) == (404, {"error": "Deck not found"})
