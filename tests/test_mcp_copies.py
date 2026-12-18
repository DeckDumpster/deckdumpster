"""The tools on /mcp that work on owned copies."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import argparse
import json
import sqlite3
from contextlib import closing

import pytest

from mtg_collector.cli import edit
from mtg_collector.db.connection import close_connection, open_connection
from mtg_collector.tenancy import paths
from tests import mcp_world
from tests.mcp_world import (  # noqa: F401 (fixtures)
    _copies,
    _copy,
    _exists,
    _hold_by_cube,
    _page,
    _status,
    provider,
    template,
    world,
)

EXPECTED_TOOLS = {
    "add_copy", "set_copy_status", "update_copy", "get_copy_history", "receive_copy",
    "delete_copy", "collection_summary",
}


def test_collection_summary_counts_owned_reserved_and_free_copies(world):
    value = world.api("GET", "/api/collection")["total_value"]
    assert world.ok("collection_summary") == {
        "owned_copies": 4, "reserved_copies": 0, "available_copies": 4,
        "decks": 0, "deck_groups": 0, "total_value": value}
    deck = world.deck()
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    mcp_world.execute(world.db, "INSERT INTO binders (id, name, created_at, updated_at) "
                                "VALUES (1, 'b', 'now', 'now')")
    mcp_world.execute(world.db, "UPDATE collection SET binder_id = 1 WHERE id = ?",
                      (world.other["copy_ids"][0],))
    assert world.ok("collection_summary") == {
        "owned_copies": 4, "reserved_copies": 1, "available_copies": 2,
        "decks": 1, "deck_groups": 0, "total_value": value}


def _found(world, q):
    rows = world.ok("search_cards", q=q)["results"]
    return sum(r["qty"] for r in rows if r["printing_id"] == world.one["printing_id"])


def _log(world, copy_id):
    return mcp_world.query(
        world.db, "SELECT from_status, to_status FROM status_log WHERE collection_id = ? "
                  "ORDER BY id", (copy_id,))


def test_set_copy_status_lost_leaves_the_searches_and_owned_brings_it_back(world):
    copy = world.one["copy_ids"][0]
    name = world.one["name"]
    before = (_found(world, "is:unassigned"), _found(world, f'"{name}"'))
    assert before[0] and before[1]
    result = world.ok("set_copy_status", copy_id=copy, status="lost")
    assert result["copy"]["status"] == "lost"
    assert (_found(world, "is:unassigned"), _found(world, f'"{name}"')) == (
        before[0] - 1, before[1] - 1)
    assert _found(world, f'status:lost "{name}"') == 1
    assert _log(world, copy)[-1:] == [("owned", "lost")]
    n = len(_log(world, copy))
    world.ok("set_copy_status", copy_id=copy, status="owned")
    assert (_found(world, "is:unassigned"), _found(world, f'"{name}"')) == before
    assert _log(world, copy)[-1:] == [("lost", "owned")] and len(_log(world, copy)) == n + 1
    world.ok("set_copy_status", copy_id=copy, status="owned")
    assert len(_log(world, copy)) == n + 1


def test_a_copy_a_constructed_deck_reserves_is_refused_by_name_and_nothing_changes(world):
    deck = world.deck("Reserver")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    copy = world.one["copy_ids"][0]
    before, log = world.snapshot(), _log(world, copy)
    assert "Reserver" in world.refused("set_copy_status", copy_id=copy, status="lost")
    assert world.snapshot() == before and _log(world, copy) == log
    assert _copies(world, world.one)[0]["status"] == "owned"


def test_a_copy_on_a_deck_that_is_not_constructed_cannot_change_status(world):
    deck = world.deck()
    world.plan(deck, world.one)
    world.add_copies(deck, world.one["copy_ids"])
    copy = world.one["copy_ids"][0]
    assert "reserved by deck" in world.refused("set_copy_status", copy_id=copy, status="lost")
    (row,) = _copies(world, world.one)
    assert (row["status"], row["deck_id"], row["reserved"]) == ("owned", deck, True)


def test_a_copy_on_a_planned_deck_is_refused_to_a_built_one(world):
    copy = world.one["copy_ids"][0]
    planned = world.deck("Planned")
    world.plan(planned, world.one)
    world.add_copies(planned, [copy])
    (row,) = _copies(world, world.one)
    assert (row["deck_id"], row["deck_name"], row["reserved"]) == (planned, "Planned", True)
    built = world.built_deck("Built")
    r = world.client.post(
        f"/api/decks/{built}/cards", json={"collection_ids": [copy]},
        headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert not r.is_success
    (row,) = _copies(world, world.one)
    assert row["deck_id"] == planned


def test_another_tenants_copy_and_an_unknown_copy_are_not_found(world):
    copy = world.one["copy_ids"][0]
    for who, cid in (("bobby", copy), ("alice", 999999)):
        assert "copy not found" in world.refused(
            "set_copy_status", who=who, copy_id=cid, status="lost")
    assert _copies(world, world.one)[0]["status"] == "owned"
    assert world.ok("set_copy_status", copy_id=copy, status="lost")["copy"]["status"] == "lost"


def _dispose(world, copy_id, new_status, **body):
    return _page(world, "POST", f"/api/collection/{copy_id}/dispose",
                 json={"new_status": new_status, **body})


def _hold_by_deck(world):
    deck = world.deck("Holder")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    return "reserved by deck", "Holder"


HOLDERS = [_hold_by_deck, _hold_by_cube]


def test_set_copy_status_refuses_a_change_the_rule_forbids(world):
    copy = world.one["copy_ids"][0]
    world.ok("set_copy_status", copy_id=copy, status="sold")
    log = _log(world, copy)
    assert world.refused("set_copy_status", copy_id=copy, status="traded") == (
        "Cannot transition from 'sold' to 'traded'")
    assert _dispose(world, copy, "traded").json() == {
        "error": "Cannot transition from 'sold' to 'traded'"}
    assert _status(world, copy) == "sold" and _log(world, copy) == log


def test_set_copy_status_records_the_sale_price_and_the_note(world):
    copy = world.one["copy_ids"][0]
    result = world.ok("set_copy_status", copy_id=copy, status="sold", sale_price=4.25,
                      note="sold at FNM")
    assert result["copy"]["status"] == "sold"
    assert mcp_world.query(
        world.db, "SELECT sale_price FROM collection WHERE id = ?", (copy,)) == [(4.25,)]
    assert mcp_world.query(
        world.db, "SELECT from_status, to_status, note FROM status_log "
                  "WHERE collection_id = ? ORDER BY id DESC LIMIT 1", (copy,)) == [
        ("owned", "sold", "sold at FNM")]


def test_set_copy_status_takes_a_new_copy_from_owned_to_ordered(world):
    """mtg-set-cube records what it bought this way."""
    (copy,) = world.ok("add_copy", printing_id=_nonfoil_only(world)["printing_id"])["copy_ids"]
    assert world.ok("set_copy_status", copy_id=copy, status="ordered")[
        "copy"]["status"] == "ordered"


@pytest.mark.parametrize("disposed", ["sold", "traded", "gifted", "lost", "removed"])
def test_the_page_disposes_of_a_copy_and_undoes_it(world, disposed):
    copy = world.one["copy_ids"][0]
    for status in (disposed, "owned"):
        assert _dispose(world, copy, status).json() == {"ok": True}
    assert _log(world, copy)[-2:] == [("owned", disposed), (disposed, "owned")]
    assert _status(world, copy) == "owned"


@pytest.mark.parametrize("hold", HOLDERS)
def test_a_held_copy_is_refused_by_the_page_and_the_tools_naming_its_holder(world, hold):
    copy = world.one["copy_ids"][0]
    message, holder = hold(world)
    log = _log(world, copy)
    refusals = [
        _dispose(world, copy, "sold").json()["error"],
        world.refused("set_copy_status", copy_id=copy, status="sold"),
        _page(world, "DELETE", f"/api/collection/{copy}?confirm=true").json()["error"],
        world.refused("delete_copy", copy_id=copy),
    ]
    assert len(set(refusals)) == 1, refusals
    assert message in refusals[0] and holder in refusals[0]
    assert _status(world, copy) == "owned" and _log(world, copy) == log


def _mtg_edit(world, *argv):
    """``mtg edit`` against alice's database, parsed by the command's own parser."""
    parser = argparse.ArgumentParser()
    edit.register(parser.add_subparsers())
    args = parser.parse_args(["edit", *map(str, argv)])
    args.db_path = world.db
    try:
        args.func(args)
    finally:
        close_connection()


def _written(world, copy_id):
    """Everything an edit could write about a copy."""
    return (mcp_world.query(world.db, "SELECT * FROM collection WHERE id = ?", (copy_id,)),
            mcp_world.query(world.db, "SELECT * FROM status_log WHERE collection_id = ? "
                                      "ORDER BY id", (copy_id,)))


@pytest.mark.parametrize("hold", HOLDERS)
def test_mtg_edit_refuses_a_held_copy_and_writes_nothing(world, hold, capsys):
    copy = world.one["copy_ids"][0]
    hold(world)
    refusal = world.refused("set_copy_status", copy_id=copy, status="sold")
    before = _written(world, copy)
    with pytest.raises(SystemExit) as exit_:
        _mtg_edit(world, copy, "--status", "sold", "--notes", "x")
    assert exit_.value.code
    assert refusal in capsys.readouterr().out
    assert _written(world, copy) == before


def test_mtg_edit_refuses_a_change_the_rule_forbids(world, capsys):
    copy = world.one["copy_ids"][0]
    world.ok("set_copy_status", copy_id=copy, status="sold")
    before = _written(world, copy)
    with pytest.raises(SystemExit) as exit_:
        _mtg_edit(world, copy, "--status", "traded")
    assert exit_.value.code
    assert "Cannot transition from 'sold' to 'traded'" in capsys.readouterr().out
    assert _written(world, copy) == before


def test_mtg_edit_makes_an_allowed_change_with_its_sale_price_and_note(world):
    copy = world.one["copy_ids"][0]
    _mtg_edit(world, copy, "--status", "sold", "--sale-price", "4.25",
              "--status-note", "sold at FNM")
    assert mcp_world.query(
        world.db, "SELECT status, sale_price FROM collection WHERE id = ?", (copy,)) == [
        ("sold", 4.25)]
    assert mcp_world.query(
        world.db, "SELECT from_status, to_status, note FROM status_log "
                  "WHERE collection_id = ? ORDER BY id DESC LIMIT 1", (copy,)) == [
        ("owned", "sold", "sold at FNM")]


@pytest.mark.parametrize("hold", HOLDERS)
def test_bulk_delete_skips_a_held_copy(world, hold):
    held, free = world.one["copy_ids"][0], world.two["copy_ids"][0]
    hold(world)
    result = _page(world, "POST", "/api/collection/bulk-delete",
                   json={"ids": [held, free]}).json()
    assert (result["skipped_ids"], result["deleted_ids"]) == ([held], [free])
    assert _exists(world, held) and not _exists(world, free)


def test_delete_copy_removes_an_unheld_copy_and_its_lineage(world):
    copy = world.one["copy_ids"][0]
    mcp_world.execute(
        world.db, "INSERT INTO ingest_lineage (collection_id, image_md5, image_path, "
                  "card_index, created_at) VALUES (?, 'm', 'p.jpg', 0, '2026-01-01')", (copy,))
    assert world.ok("delete_copy", copy_id=copy) == {"deleted": copy}
    assert not _exists(world, copy)
    assert mcp_world.query(
        world.db, "SELECT 1 FROM ingest_lineage WHERE collection_id = ?", (copy,)) == []


def test_delete_copy_refuses_a_sold_copy_as_the_page_does(world):
    copy = world.one["copy_ids"][0]
    world.ok("set_copy_status", copy_id=copy, status="sold")
    refused = world.refused("delete_copy", copy_id=copy)
    assert refused == _page(
        world, "DELETE", f"/api/collection/{copy}?confirm=true").json()["error"]
    assert "only 'owned' or 'ordered'" in refused and _exists(world, copy)


def test_delete_copy_finds_no_other_tenants_copy_and_no_unknown_one(world):
    copy = world.one["copy_ids"][0]
    for who, cid in (("bobby", copy), ("alice", 999999)):
        assert "copy not found" in world.refused("delete_copy", who=who, copy_id=cid)
    assert _exists(world, copy)


@pytest.mark.parametrize("status,allowed", [
    ("sold", ["owned"]), ("removed", ["owned"]), ("listed", ["owned", "sold"])])
def test_the_page_is_told_what_each_copy_may_change_to(world, status, allowed):
    copy = world.one["copy_ids"][0]
    world.ok("set_copy_status", copy_id=copy, status=status)
    served = world.api(
        "GET", f"/api/collection/copies?printing_id={world.one['printing_id']}")
    (row,) = [c for c in served if c["id"] == copy]
    assert row["allowed_statuses"] == allowed and row["status_allows_delete"] is False


def test_the_page_is_told_an_owned_copy_may_be_deleted_or_disposed(world):
    served = world.api(
        "GET", f"/api/collection/copies?printing_id={world.one['printing_id']}")
    (row,) = served
    assert row["status_allows_delete"] is True
    assert row["allowed_statuses"] == [
        "listed", "sold", "traded", "gifted", "lost", "removed", "ordered"]


def _printing_with(world, finishes_sql):
    (row,) = mcp_world.query(
        world.db, "SELECT printing_id FROM printings WHERE " + finishes_sql +
        " ORDER BY printing_id LIMIT 1")
    return {"printing_id": row[0]}


def _nonfoil_only(world):
    return _printing_with(world, "finishes = '[\"nonfoil\"]'")


def _several(world):
    p = _printing_with(world, "json_array_length(finishes) > 1")
    (fin,) = mcp_world.query(world.db, "SELECT finishes FROM printings WHERE printing_id = ?",
                             (p["printing_id"],))
    return p, json.loads(fin[0])


def _unassigned(world, card):
    rows = world.ok("search_cards", q="is:unassigned")["results"]
    return sum(r["qty"] for r in rows if r["printing_id"] == card["printing_id"])


def test_add_copy_on_a_nonfoil_only_printing_makes_one_owned_copy_a_deck_can_reserve(world):
    card = _nonfoil_only(world)
    before = _unassigned(world, card)
    (copy_id,) = world.ok("add_copy", **card)["copy_ids"]
    (row,) = _copies(world, card)
    assert (row["copy_id"], row["status"], row["finish"], row["condition"],
            row["reserved"]) == (copy_id, "owned", "nonfoil", "Near Mint", False)
    assert _unassigned(world, card) == before + 1
    deck = world.deck()
    lines = world.ok("set_deck_lines", id=deck, lines=[world.line(card)])["lines"]
    assert [c["copy_id"] for c in lines[0]["copies"]] == [copy_id]


def test_add_copy_qty_three_makes_three_copies_with_three_ids(world):
    card = _nonfoil_only(world)
    made = world.ok("add_copy", qty=3, condition="Lightly Played", **card)
    ids = made["copy_ids"]
    assert sorted(c["copy_id"] for c in made["copies"]) == sorted(ids)
    assert {c["condition"] for c in made["copies"]} == {"Lightly Played"}
    assert len(set(ids)) == 3
    assert sorted(c["copy_id"] for c in _copies(world, card)) == sorted(ids)
    assert {c["condition"] for c in _copies(world, card)} == {"Lightly Played"}


def test_add_copy_refuses_a_finish_the_printing_lacks_and_names_its_finishes(world):
    card = _nonfoil_only(world)
    assert "nonfoil" in world.refused("add_copy", finish="etched", **card)
    assert _copies(world, card) == []
    many, finishes = _several(world)
    text = world.refused("add_copy", **many)
    assert all(f in text for f in finishes)
    assert _copies(world, many) == []


def test_add_copy_unknown_printing_is_refused(world):
    before = mcp_world.query(world.db, "SELECT COUNT(*) FROM collection")
    assert "unknown printing_id" in world.refused("add_copy", printing_id="no-such")
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM collection") == before


def test_add_copy_belongs_to_the_caller_only(world):
    card = {"printing_id": world.one["printing_id"]}
    # Bobby's file holds no catalogue in this world; give him one printing's rows.
    bobby = str(paths.tenant_db_file(world.ids["bobby"]))
    with closing(open_connection(bobby, wal=False)) as conn:
        conn.execute("ATTACH ? AS alice", (world.db,))
        conn.execute("INSERT OR IGNORE INTO sets SELECT s.* FROM alice.sets s "
                     "JOIN alice.printings p ON p.set_code = s.set_code "
                     "WHERE p.printing_id = ?", (card["printing_id"],))
        conn.execute("INSERT OR IGNORE INTO cards SELECT c.* FROM alice.cards c "
                     "JOIN alice.printings p ON p.oracle_id = c.oracle_id "
                     "WHERE p.printing_id = ?", (card["printing_id"],))
        conn.execute("INSERT INTO printings SELECT * FROM alice.printings "
                     "WHERE printing_id = ?", (card["printing_id"],))
        conn.commit()
    alice = _copies(world, card)
    owned = world.ok("collection_summary")["owned_copies"]
    (copy_id,) = world.ok("add_copy", who="bobby", finish="nonfoil", **card)["copy_ids"]
    assert [c["copy_id"] for c in world.ok(
        "get_card", who="bobby", printing_id=card["printing_id"])["copies"]] == [copy_id]
    assert _copies(world, card) == alice
    assert world.ok("collection_summary")["owned_copies"] == owned


def test_add_copy_fulfils_a_matching_wishlist_entry_as_the_web_does(world):
    card = _nonfoil_only(world)
    mcp_world.execute(world.db, "INSERT INTO wishlist (oracle_id, printing_id, added_at) "
                      "SELECT oracle_id, printing_id, '2026-01-01T00:00:00Z' FROM printings WHERE printing_id = ?",
                      (card["printing_id"],))
    world.ok("add_copy", **card)
    (row,) = mcp_world.query(world.db, "SELECT fulfilled_at FROM wishlist WHERE printing_id = ?",
                             (card["printing_id"],))
    assert row[0] is not None


def test_add_copy_fulfils_an_oracle_level_wishlist_entry(world):
    card = _nonfoil_only(world)
    mcp_world.execute(world.db, "INSERT INTO wishlist (oracle_id, added_at) "
                      "SELECT oracle_id, '2026-01-01T00:00:00Z' FROM printings "
                      "WHERE printing_id = ?", (card["printing_id"],))
    world.ok("add_copy", **card)
    (row,) = mcp_world.query(world.db, "SELECT fulfilled_at FROM wishlist")
    assert row[0] is not None


def test_the_web_add_still_reports_the_wishlist_row_it_fulfilled(world):
    card = _nonfoil_only(world)
    mcp_world.execute(world.db, "INSERT INTO wishlist (oracle_id, printing_id, added_at) "
                      "SELECT oracle_id, printing_id, '2026-01-01T00:00:00Z' FROM printings "
                      "WHERE printing_id = ?", (card["printing_id"],))
    (wish,) = mcp_world.query(world.db, "SELECT id FROM wishlist")
    added = world.api("POST", "/api/collection", json=card)
    assert added["fulfilled_wishlist_id"] == wish[0]
    assert mcp_world.query(
        world.db, "SELECT fulfilled_at FROM wishlist WHERE id = ?", wish)[0][0] is not None


def test_update_copy_changes_condition_and_price_and_get_card_shows_both(world):
    copy_id = world.one["copy_ids"][0]
    done = world.ok("update_copy", copy_id=copy_id, condition="Lightly Played",
                    purchase_price=3.5)
    seen = _copy(world, world.one, copy_id)
    assert done["copy"] == seen
    assert (seen["condition"], seen["purchase_price"]) == ("Lightly Played", 3.5)
    world.ok("update_copy", copy_id=copy_id, purchase_price=None)
    seen = _copy(world, world.one, copy_id)
    assert (seen["condition"], seen["purchase_price"]) == ("Lightly Played", None)


def test_update_copy_moves_a_copy_to_another_printing(world):
    card = _nonfoil_only(world)
    copy_id = world.one["copy_ids"][0]
    world.ok("update_copy", copy_id=copy_id, printing_id=card["printing_id"])
    assert _copy(world, card, copy_id)["finish"] == "nonfoil"


@pytest.mark.parametrize("change,message", [
    ({"finish": "etched"}, "finish 'etched' is not offered by printing"),
    ({"printing_id": "no-such"}, "unknown printing_id 'no-such'"),
])
def test_update_copy_and_the_page_refuse_alike_and_change_nothing(world, change, message):
    card = _nonfoil_only(world)
    (copy_id,) = world.ok("add_copy", **card)["copy_ids"]
    before = _copy(world, card, copy_id)
    text = world.refused("update_copy", copy_id=copy_id, condition="Damaged", **change)
    assert message in text
    r = _page(world, "PUT", f"/api/collection/{copy_id}", json=change)
    assert (r.status_code, r.json()) == (400, {"error": text})
    assert _copy(world, card, copy_id) == before


def test_update_copy_refuses_a_finish_the_new_printing_lacks(world):
    card = _nonfoil_only(world)
    copy_id = world.one["copy_ids"][0]
    assert "not offered" in world.refused(
        "update_copy", copy_id=copy_id, printing_id=card["printing_id"], finish="foil")
    assert _copies(world, card) == []


def test_the_page_refuses_a_condition_that_is_not_one(world):
    copy_id = world.one["copy_ids"][0]
    r = _page(world, "PUT", f"/api/collection/{copy_id}", json={"condition": "Mint"})
    assert r.status_code == 400 and "invalid condition" in r.json()["error"]


def test_get_copy_history_is_what_the_page_reads(world):
    copy_id = world.one["copy_ids"][0]
    world.add_copies(world.built_deck(), [copy_id])
    deck = world.ok("list_decks")["decks"][0]["id"]
    world.api("DELETE", f"/api/decks/{deck}/cards", json={"collection_ids": [copy_id]})
    world.ok("set_copy_status", copy_id=copy_id, status="lost")
    history = world.ok("get_copy_history", copy_id=copy_id)
    assert history == world.api("GET", f"/api/collection/{copy_id}/history")
    assert history["status_history"][-1]["to_status"] == "lost"
    assert len(history["movement_history"]) == 2


def test_a_copy_says_when_it_landed_and_what_it_came_from(world):
    copy_id = world.one["copy_ids"][0]
    added = _copy(world, world.one, copy_id)
    assert added["landed_at"] and added["source"] is None

    with closing(sqlite3.connect(world.db)) as conn, conn:
        conn.execute("INSERT INTO orders (id, seller_name, created_at) VALUES (7, 'Casket', '2026-09-01')")
        conn.execute("UPDATE collection SET order_id = 7 WHERE id = ?", (copy_id,))
    world.ok("set_copy_status", copy_id=copy_id, status="ordered")
    assert _copy(world, world.one, copy_id)["landed_at"] is None

    world.ok("receive_copy", copy_id=copy_id)
    seen = _copy(world, world.one, copy_id)
    # Landed is the first time it was owned, which here was when it was added.
    assert seen["landed_at"] == added["landed_at"]
    assert seen["source"] == {"kind": "order", "id": 7, "name": "Order #7"}
    history = world.ok("get_copy_history", copy_id=copy_id)["status_history"]
    assert history[0]["note"] == "Order #7"


def test_receive_copy_makes_an_ordered_copy_owned(world):
    copy_id = world.one["copy_ids"][0]
    world.ok("set_copy_status", copy_id=copy_id, status="ordered")
    done = world.ok("receive_copy", copy_id=copy_id)
    assert (done["received"], done["copy"]["status"]) == (1, "owned")
    again = world.ok("receive_copy", copy_id=copy_id)
    assert (again["received"], again["copy"]["status"]) == (0, "owned")


@pytest.mark.parametrize("tool,extra", [
    ("update_copy", {"condition": "Damaged"}), ("get_copy_history", {}), ("receive_copy", {}),
])
def test_the_copy_tools_find_no_unknown_copy(world, tool, extra):
    assert world.refused(tool, copy_id=99999, **extra) == "copy not found"
    assert world.refused(tool, who="bobby", copy_id=world.one["copy_ids"][0],
                         **extra) == "copy not found"


def test_a_move_to_a_one_finish_printing_takes_that_finish(world):
    card = _nonfoil_only(world)
    copy_id = world.one["copy_ids"][0]
    mcp_world.execute(world.db, "UPDATE collection SET finish = 'foil' WHERE id = ?", (copy_id,))
    world.api("PUT", f"/api/collection/{copy_id}", json={"printing_id": card["printing_id"]})
    assert _copy(world, card, copy_id)["finish"] == "nonfoil"


def test_a_move_to_a_printing_without_the_copys_finish_is_refused(world):
    many, finishes = _several(world)
    copy_id = world.one["copy_ids"][0]
    unoffered = min({"nonfoil", "foil", "etched"} - set(finishes))
    mcp_world.execute(world.db, "UPDATE collection SET finish = ? WHERE id = ?",
                      (unoffered, copy_id))
    text = world.refused("update_copy", copy_id=copy_id, **many)
    assert f"finish '{unoffered}' is not offered" in text
    r = _page(world, "PUT", f"/api/collection/{copy_id}", json=many)
    assert (r.status_code, r.json()) == (400, {"error": text})
    assert _copy(world, world.one, copy_id)["finish"] == unoffered


def test_the_page_cannot_clear_a_copys_finish(world):
    copy_id = world.one["copy_ids"][0]
    r = _page(world, "PUT", f"/api/collection/{copy_id}", json={"finish": None})
    assert r.status_code == 400, r.text
    assert _copy(world, world.one, copy_id)["finish"] == "nonfoil"
