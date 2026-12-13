"""The v1 tool contract on /mcp (sp-oargj8), through auth, tenant binding and transport."""

import argparse
import json
import shutil
from collections import Counter
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from mtg_collector.cli import edit
from mtg_collector.db.connection import close_connection, open_connection
from mtg_collector.mcp_digest import lines_digest
from mtg_collector.search.keywords import load_keywords
from mtg_collector.services.pack_generator import PackGenerator
from mtg_collector.tenancy import paths
from tests import mcp_world
from tests.mcp_world import provider, template  # noqa: F401  (fixtures)

TOOLS = {"search_cards", "get_card", "query_help", "collection_summary", "list_decks",
         "get_deck", "create_deck", "set_deck_lines", "release_deck", "delete_deck",
         "list_binders", "get_binder", "create_binder", "update_binder", "delete_binder",
         "add_binder_copies", "remove_binder_copies", "move_binder_copies",
         "set_binder_position", "validate_deck", "get_cards", "list_groups", "get_group", "create_group",
         "list_wishlist", "get_wishlist_entry", "add_wishlist", "update_wishlist_entry",
         "fulfill_wishlist_entry", "delete_wishlist_entry",
         "update_group", "delete_group", "update_deck", "set_copy_status", "add_copy",
         "import_list", "import_order", "import_ids", "list_batches", "get_batch",
         "update_batch", "assign_batch_to_deck", "delete_batch",
         "swap_deck_copy", "delete_copy", "list_cubes", "get_cube", "create_cube",
         "find_commanders", "browse_commanders", "start_commander_deck",
         "get_commander_deck", "save_deck_plan", "add_commander_card", "add_basic_lands",
         "bling_deck", "analyze_mana", "find_cards_by_name", "find_jumpstart_cards",
         "find_printings_by_name", "insert_jumpstart_deck", "remove_planned_cards",
         "update_cube", "delete_cube", "set_cube_list", "set_cube_line", "build_cube_list",
         "upload_photo", "get_photo", "list_photos", "confirm_photo_cards", "correct_photo_card",
         "skip_photo_card", "delete_photo", "reset_photo", "refinish_photo", "detect_corners",
         "commit_corners",
         "hold_cube_copies", "release_cube_copies", "add_cube_packs", "remove_cube_packs",
         "get_value", "get_value_history", "get_set_values",
         "list_boxes", "get_box", "create_box", "update_box", "delete_box",
         "add_box_copies", "remove_box_copies", "move_box_copies",
         "list_orders", "get_order", "create_order", "update_order", "add_order_copies",
         "receive_order", "delete_order", "list_sets", "get_set_cards", "generate_booster",
         "get_booster_sheets", "search_sealed_products", "get_sealed_product",
         "list_sealed", "get_sealed", "add_sealed", "update_sealed", "dispose_sealed",
         "delete_sealed", "open_sealed",
         "update_copy", "get_copy_history",
         "get_price_history", "receive_copy", "add_deck_copies", "remove_deck_copies",
         "move_deck_copies"}
INVALID_PARAMS = -32602


class World:
    def __init__(self, client, provider, ids, held):
        self.client = client
        self.ids = ids
        self.two, self.one, self.other = held
        self.tokens = {h: mcp_world.token_for(provider, h) for h in ids}
        self.db = str(paths.tenant_db_file(ids["alice"]))

    def rpc(self, method, params=None, who="alice"):
        r = self.client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            headers={"Accept": "application/json",
                     "Authorization": f"Bearer {self.tokens[who]}"})
        assert r.headers["content-type"].startswith("application/json"), (r.status_code, r.text)
        return r.json()

    def call(self, tool, who="alice", **arguments):
        body = self.rpc("tools/call", {"name": tool, "arguments": arguments}, who)
        assert "result" in body, body
        return body["result"]

    def ok(self, tool, who="alice", **arguments):
        result = self.call(tool, who, **arguments)
        assert not result.get("isError"), result["content"][0]["text"]
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
        return result["structuredContent"]

    def refused(self, tool, who="alice", **arguments):
        result = self.call(tool, who, **arguments)
        assert result.get("isError") is True, result
        return result["content"][0]["text"]

    def deck(self, name="Deck", **arguments):
        return self.ok("create_deck", name=name, **arguments)["deck"]["id"]

    def line(self, card, qty=1, **extra):
        return {"printing_id": card["printing_id"], "qty": qty, **extra}

    def api(self, method, url, **kwargs):
        r = self.client.request(
            method, url, headers={"Authorization": f"Bearer {self.tokens['alice']}"}, **kwargs)
        assert r.is_success, r.text
        return r.json()

    def built_deck(self, name="Loose"):
        """A constructed deck made the way the web makes one: no plan, no copies."""
        return self.api("POST", "/api/decks", json={"name": name, "state": "constructed"})["id"]

    def add_copies(self, deck, ids, zone="mainboard"):
        self.api("POST", f"/api/decks/{deck}/cards",
                 json={"collection_ids": ids, "zone": zone})

    def plan(self, deck, card, qty=1):
        mcp_world.execute(
            self.db, "INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity, "
                     "finish) VALUES (?, ?, 'mainboard', ?, 'nonfoil')",
            (deck, card["printing_id"], qty))

    def snapshot(self):
        return [mcp_world.query(self.db, f"SELECT * FROM {t} ORDER BY id")
                for t in ("decks", "deck_expected_cards", "deck_cards", "movement_log")]


@pytest.fixture
def world(tmp_path, monkeypatch, template, provider, copy_db, migrated_fixture_db):
    template_home, ids, held = template
    app = mcp_world.build_app(tmp_path, monkeypatch, provider, template_home, copy_db,
                              generator=PackGenerator(str(migrated_fixture_db)))
    with TestClient(app, base_url="https://magic.test", follow_redirects=False) as client:
        yield World(client, provider, ids, held)


# --- protocol ------------------------------------------------------------------

def test_initialize_and_tools_list_name_every_tool_with_an_object_schema(world):
    init = world.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "t", "version": "0"}})["result"]
    assert init["capabilities"]["tools"] is not None
    assert init["protocolVersion"]
    tools = world.rpc("tools/list")["result"]["tools"]
    assert {t["name"] for t in tools} == TOOLS
    for tool in tools:
        assert tool["description"], tool["name"]
        assert tool["inputSchema"]["type"] == "object", tool["name"]
        # The Claude API refuses a tool whose schema has a top-level combinator.
        assert not {"oneOf", "anyOf", "allOf"} & set(tool["inputSchema"]), tool["name"]


@pytest.mark.parametrize("name,arguments", [
    ("no_such_tool", {}),
    ("get_deck", {}),
    ("get_deck", {"id": "1"}),
    ("list_decks", {"surprise": 1}),
    ("set_deck_lines", {"id": 1, "lines": [{"printing_id": "x", "qty": 0}]}),
    ("set_deck_lines", {"id": 1, "lines": [{"printing_id": "x", "qty": 1, "zone": "maybe"}]}),
    ("get_card", {}),
    ("get_card", {"set": "abc"}),
    ("get_card", {"printing_id": "x", "set": "abc", "collector_number": "1"}),
    ("set_copy_status", {"copy_id": 1, "status": "misplaced"}),
    ("set_copy_status", {"copy_id": 1}),
    ("set_copy_status", {"copy_id": 1, "status": "sold", "sale_price": "4"}),
    ("delete_copy", {}),
    ("add_copy", {"printing_id": "x", "qty": 0}),
    ("add_copy", {"printing_id": "x", "condition": "Mint"}),
    ("swap_deck_copy", {"id": 1, "out_copy_id": 1}),
    ("get_set_cards", {}),
    ("get_set_cards", {"set_code": "fdn", "sections": ["tokens"]}),
    ("get_set_cards", {"set_code": "fdn", "offset": 2**70}),
    ("generate_booster", {"set_code": "fdn"}),
    ("get_booster_sheets", {"product": "play"}),
    ("add_sealed", {}),
    ("add_sealed", {"sealed_product_uuid": "x", "quantity": 0}),
    ("add_sealed", {"sealed_product_uuid": "x", "condition": "Mint"}),
    ("dispose_sealed", {"ids": [], "status": "sold"}),
    ("dispose_sealed", {"ids": [1], "status": "lost"}),
    ("update_copy", {"copy_id": 1, "condition": "Mint"}),
    ("update_copy", {"copy_id": 1, "status": "sold"}),
    ("get_copy_history", {}),
    ("get_price_history", {"set": "abc"}),
    ("receive_copy", {}),
    ("add_deck_copies", {"id": 1, "copy_ids": []}),
    ("add_deck_copies", {"id": 1, "copy_ids": [1], "zone": "maybe"}),
    ("remove_deck_copies", {"id": 1}),
    ("move_deck_copies", {"copy_ids": [1]}),
])
def test_an_unknown_tool_or_bad_arguments_is_a_json_rpc_error(world, name, arguments):
    body = world.rpc("tools/call", {"name": name, "arguments": arguments})
    assert body["error"]["code"] == INVALID_PARAMS, body


def test_get_on_mcp_is_405_not_a_stream_that_never_ends(world):
    r = world.client.get("/mcp", headers={"Accept": "text/event-stream",
                                          "Authorization": f"Bearer {world.tokens['alice']}"})
    assert r.status_code == 405


def test_each_listener_serves_mcp_on_its_own_event_loop(world):
    """Two listeners share one app, each with its own lifespan and loop."""
    first = world.client
    with TestClient(first.app, base_url="https://magic.test") as second:
        world.client = second
        assert world.ok("list_decks") == {"decks": []}
        world.client = first
        assert world.ok("list_decks") == {"decks": []}
    assert world.ok("list_decks") == {"decks": []}  # the second listener has gone


def test_a_tenant_with_no_database_is_refused_and_none_is_created(world):
    db = paths.tenant_db_file(world.ids["bobby"])
    for sibling in paths.tenant_sqlite_siblings(world.ids["bobby"]):
        sibling.unlink(missing_ok=True)
    assert "no collection data" in world.refused("list_decks", who="bobby")
    assert "no collection data" in world.refused("search_cards", who="bobby", q="t:creature")
    assert not db.exists()


# --- search, cards, help ---------------------------------------------------------

def test_search_cards_pages_with_next_cursor(world):
    first = world.ok("search_cards", q="t:creature", limit=1)
    assert len(first["results"]) == 1 and first["next_cursor"]
    second = world.ok("search_cards", q="t:creature", limit=1, cursor=first["next_cursor"])
    assert second["results"] and second["results"] != first["results"]
    assert world.ok("search_cards", who="bobby", q="t:creature")["results"] == []


def test_a_bad_query_is_refused_with_the_parsers_message_and_position(world):
    from mtg_collector.search import SearchError, parse_query

    with pytest.raises(SearchError) as parsed:
        parse_query("((t:creature")
    text = world.refused("search_cards", q="((t:creature")
    assert str(parsed.value) in text and "position" in text


def test_a_cursor_from_another_query_is_refused(world):
    cursor = world.ok("search_cards", q="t:creature", limit=1)["next_cursor"]
    assert "cursor" in world.refused("search_cards", q="t:land", limit=1, cursor=cursor)


def test_query_help_and_the_search_description_come_from_the_keyword_file(world):
    entries = load_keywords()
    assert world.ok("query_help") == {"terms": entries}
    tools = world.rpc("tools/list")["result"]["tools"]
    description = next(t for t in tools if t["name"] == "search_cards")["description"]
    for entry in entries:
        for text in (entry["canonical"], entry["help"], *entry["aliases"], *entry["operators"]):
            assert text in description, text


def test_the_search_description_says_placement_fields_hold_for_every_copy(world):
    tools = world.rpc("tools/list")["result"]["tools"]
    description = next(t for t in tools if t["name"] == "search_cards")["description"]
    assert "appear only when they hold for every copy in the row" in description
    assert "is:unassigned" in description and "get_card" in description


def _without_copies(card):
    return {k: v for k, v in card.items() if k != "copies"}


def test_get_card_by_printing_id_and_by_set_and_number_agree(world):
    by_id = world.ok("get_card", printing_id=world.one["printing_id"])
    assert by_id["name"] == world.one["name"]
    by_number = world.ok("get_card", set=by_id["set_code"].upper(),
                         collector_number=by_id["collector_number"])
    assert by_number == by_id
    rest = world.client.get(f"/api/card/{world.one['printing_id']}",
                            headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert rest.json() == _without_copies(by_id)


def test_the_card_routes_and_get_card_serve_prices_and_the_card_kingdom_link(world):
    printing = world.one["printing_id"]
    card = _without_copies(world.ok("get_card", printing_id=printing))
    key = (card["set_code"], card["collector_number"])
    mcp_world.execute(world.db, "DELETE FROM latest_prices WHERE set_code = ? "
                                "AND collector_number = ?", key)
    for source, price_type, price in (("tcgplayer", "normal", 1.25),
                                      ("cardkingdom", "normal", 2.5),
                                      ("cardkingdom", "buylist_normal", 0.75)):
        mcp_world.execute(
            world.db, "INSERT INTO latest_prices (set_code, collector_number, source, "
                      "price_type, price, observed_at) VALUES (?, ?, ?, ?, ?, '2026-01-01')",
            (*key, source, price_type, price))
    mcp_world.execute(world.db, "DELETE FROM mtgjson_printings WHERE printing_id = ?",
                      (printing,))
    mcp_world.execute(
        world.db, "INSERT INTO mtgjson_printings (uuid, printing_id, name, set_code, number, "
                  "ck_url, imported_at) VALUES ('u', ?, 'n', ?, ?, 'https://ck.test/c', 'now')",
        (printing, *key))
    expected = {**card, "tcg_price": "1.25", "ck_price": "0.75",
                "ck_url": "https://ck.test/c"}
    assert _without_copies(world.ok("get_card", printing_id=printing)) == expected
    headers = {"Authorization": f"Bearer {world.tokens['alice']}"}
    for url in (f"/api/card/{printing}",
                f"/api/card/by-set-cn?set={key[0]}&cn={key[1]}"):
        r = world.client.get(url, headers=headers)
        assert r.status_code == 200 and r.json() == expected, url
    for url in ("/api/card/nope", "/api/card/by-set-cn?set=zzz&cn=1"):
        r = world.client.get(url, headers=headers)
        assert (r.status_code, r.json()) == (404, {"error": "Card not found"}), url


@pytest.mark.parametrize("arguments", [{"printing_id": "nope"},
                                       {"set": "zzz", "collector_number": "1"}])
def test_get_card_refuses_an_unknown_card(world, arguments):
    assert "card not found" in world.refused("get_card", **arguments)


# --- decks -----------------------------------------------------------------------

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


def test_create_deck_returns_the_deck_and_list_decks_lists_it(world):
    created = world.ok("create_deck", name="Goblins", format="commander", description="d")
    assert created["lines"] == []
    assert (created["deck"]["name"], created["deck"]["state"]) == ("Goblins", "idea")
    assert [d["name"] for d in world.ok("list_decks")["decks"]] == ["Goblins"]
    assert world.ok("get_deck", id=created["deck"]["id"]) == created


@pytest.mark.parametrize("arguments,message", [
    ({"name": ""}, "name is required"),
    ({"name": "x", "deck_group": "nope"}, "does not exist"),
])
def test_create_deck_refusals_create_nothing(world, arguments, message):
    assert message in world.refused("create_deck", **arguments)
    assert world.ok("list_decks")["decks"] == []


@pytest.mark.parametrize("name,extra", [
    ("get_deck", {}), ("release_deck", {}), ("delete_deck", {}), ("validate_deck", {}),
    ("set_deck_lines", {"lines": []}), ("update_deck", {"name": "x"}),
    ("swap_deck_copy", {"out_copy_id": 1, "in_copy_id": 2}),
])
def test_an_unknown_deck_is_refused(world, name, extra):
    assert "deck not found" in world.refused(name, id=999, **extra)


@pytest.mark.parametrize("name,extra", [
    ("get_deck", {}), ("release_deck", {}), ("delete_deck", {}), ("validate_deck", {}),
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
                                     "collector_number", "finish"}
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
     "unknown key 'colour'; update_deck takes id, name, description, format, deck_group"),
])
def test_a_refused_update_deck_changes_no_row(world, arguments, message):
    world.ok("create_group", name="Cube")
    deck = world.deck("Pack 1", deck_group="Cube")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    before = world.snapshot(), _group_rows(world)
    assert world.refused("update_deck", id=deck, **arguments) == message
    assert (world.snapshot(), _group_rows(world)) == before


# --- binders -------------------------------------------------------------------

def test_every_resource_a_tool_creates_can_be_read_listed_updated_and_deleted():
    resources = [name.removeprefix("create_") for name in TOOLS if name.startswith("create_")]
    assert {f"{verb}_{r}" for r in resources for verb in ("get", "update", "delete")} <= TOOLS
    assert {f"list_{r}{'es' if r.endswith('x') else 's'}" for r in resources} <= TOOLS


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


# --- card batches and the digest ---------------------------------------------------

def test_tools_list_carries_the_group_and_batch_schemas(world):
    schemas = {t["name"]: t["inputSchema"] for t in world.rpc("tools/list")["result"]["tools"]}
    expected = {
        "list_groups": (set(), set()),
        "get_group": ({"id", "name"}, set()),
        "create_group": ({"name", "description", "format"}, {"name"}),
        "update_group": ({"id", "name", "description", "format"}, {"id"}),
        "delete_group": ({"id", "decks"}, {"id", "decks"}),
        "update_deck": ({"id", "name", "description", "format", "deck_group"}, {"id"}),
        "get_cards": ({"ids"}, {"ids"}),
        "list_decks": ({"group"}, set()),
    }
    for name, (properties, required) in expected.items():
        assert set(schemas[name]["properties"]) == properties, name
        assert set(schemas[name].get("required", [])) == required, name
    assert schemas["get_cards"]["properties"]["ids"]["maxItems"] == 500
    assert schemas["delete_group"]["properties"]["decks"]["enum"] == ["ungroup", "delete"]


def test_get_cards_serves_what_get_card_serves_once_per_id(world):
    ids = [c["printing_id"] for c in (world.two, world.one)]
    result = world.ok("get_cards", ids=[ids[0], "nope", ids[1], ids[0], "nope"])
    assert result == {"cards": {i: _without_copies(world.ok("get_card", printing_id=i))
                                for i in ids},
                      "missing": ["nope"]}
    assert list(result["cards"]) == ids


def test_get_cards_takes_500_ids_after_removing_duplicates_and_no_more(world):
    ids = [f"id-{n}" for n in range(500)]
    assert world.ok("get_cards", ids=ids + ids[:5])["missing"] == ids
    assert world.refused("get_cards", ids=[*ids, "id-500"]) == (
        "get_cards takes at most 500 ids; got 501")


def test_get_cards_refuses_an_entry_that_is_not_a_string(world):
    body = world.rpc("tools/call", {"name": "get_cards", "arguments": {"ids": ["a", 1]}})
    assert body["error"]["code"] == INVALID_PARAMS, body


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


# --- rules fields on card objects --------------------------------------------------

RULES_FIELDS = ("oracle_text", "power", "toughness", "keywords", "min_rarity")


def _rules(card):
    return {field: card[field] for field in RULES_FIELDS if field in card}


def test_min_rarity_is_the_lowest_printing_rarity_of_the_card(world):
    angel = world.ok("get_card", set="8ED", collector_number="45")
    assert angel["rarity"] == "rare"
    assert angel["min_rarity"] == "uncommon"
    assert (angel["power"], angel["toughness"]) == ("4", "4")
    assert sorted(angel["keywords"]) == ["Flying", "Vigilance"]
    entity = world.ok("get_card", set="DDH", collector_number="18")
    assert (entity["min_rarity"], entity["keywords"]) == ("rare", [])


def test_a_special_rarity_counts_only_when_it_is_the_cards_only_rarity(fixture_copy):
    from mtg_collector.db.card_rules import card_rules

    with closing(open_connection(str(fixture_copy), wal=False)) as conn:
        (entity,) = conn.execute(
            "SELECT printing_id FROM printings WHERE set_code = 'ddh' "
            "AND collector_number = '18'").fetchone()
        columns = [r["name"] for r in conn.execute("PRAGMA table_info(printings)")]
        changed = {"printing_id": "'p-special'", "collector_number": "'18s'",
                   "rarity": "'special'"}
        conn.execute(
            f"INSERT INTO printings ({', '.join(columns)}) SELECT "
            f"{', '.join(changed.get(c, c) for c in columns)} FROM printings "
            "WHERE printing_id = ?", (entity,))
        (only,) = conn.execute(
            "SELECT MIN(printing_id) FROM printings GROUP BY oracle_id "
            "HAVING COUNT(*) = 1 AND MIN(printing_id) != ? LIMIT 1", (entity,)).fetchone()
        conn.execute("UPDATE printings SET rarity = 'special' WHERE printing_id = ?", (only,))
        found = card_rules(conn, [entity, only, "nope"])
    assert {i: rules["min_rarity"] for i, rules in found.items()} == {
        entity: "rare", only: "special"}


def test_a_double_faced_card_carries_the_text_of_both_faces(world):
    card = world.ok("get_card", set="LCI", collector_number="88")
    ((raw,),) = mcp_world.query(
        world.db, "SELECT raw_json FROM printings WHERE printing_id = ?",
        (card["printing_id"],))
    front, back = (face["oracle_text"] for face in json.loads(raw)["card_faces"])
    assert front != back
    assert card["oracle_text"] == f"{front}\n//\n{back}"
    assert card["power"] == "4"
    instant = world.ok("get_card", set="FDN", collector_number="188")
    assert instant["type_line"] == "Instant" and instant["oracle_text"]
    assert not {"power", "toughness"} & set(instant)


def test_a_reversible_cards_repeated_face_text_is_given_once(world):
    ((printing_id, raw),) = mcp_world.query(
        world.db, "SELECT printing_id, raw_json FROM printings "
                  "WHERE layout = 'reversible_card' ORDER BY printing_id LIMIT 1")
    faces = [face["oracle_text"] for face in json.loads(raw)["card_faces"]]
    assert len(faces) == 2 and faces[0] == faces[1]
    assert world.ok("get_card", printing_id=printing_id)["oracle_text"] == faces[0]


def test_every_card_object_carries_the_rules_fields(world):
    def expected(printing_id):
        rules = _rules(world.ok("get_card", printing_id=printing_id))
        assert set(rules) == set(RULES_FIELDS)  # every card compared is a creature
        return rules

    ids = [world.two["printing_id"], world.one["printing_id"]]
    batch = world.ok("get_cards", ids=ids)["cards"]
    assert {i: _rules(c) for i, c in batch.items()} == {i: expected(i) for i in ids}

    deck = world.deck()
    world.ok("set_deck_lines", id=deck,
             lines=[world.line(world.two, 2), world.line(world.one)])
    document = world.ok("get_deck", id=deck)
    assert {i: _rules(c) for i, c in document["cards"].items()} == {
        i: expected(i) for i in ids}

    # A new deck has no lines, so create_deck has no card to carry.
    assert world.ok("create_deck", name="Empty")["cards"] == {}

    owned = {r["printing_id"]: r
             for r in world.ok("search_cards", q="t:creature")["results"]}
    for printing_id in ids:
        assert _rules(owned[printing_id]) == expected(printing_id)

    (angel,) = [r for r in world.ok("search_cards", q="is:unowned s:8ed cn:45")["results"]
                if r["collector_number"] == "45"]
    assert angel["owned"] is False
    assert _rules(angel) == expected(angel["printing_id"])


def test_the_tool_descriptions_name_the_rules_fields(world):
    tools = {t["name"]: t["description"] for t in world.rpc("tools/list")["result"]["tools"]}
    for name in ("search_cards", "get_card"):
        for field in RULES_FIELDS:
            assert field in tools[name], (name, field)
    assert "line holding //" in tools["get_deck"]


# --- deck groups -------------------------------------------------------------------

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
    assert [(d["name"], d["deck_group"]) for d in world.ok("list_decks")["decks"]] == [
        ("Pack 1", None)]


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


# --- copies and set_copy_status (sp-vuobja) ---------------------------------------

def _copies(world, card):
    return world.ok("get_card", printing_id=card["printing_id"])["copies"]


def _found(world, q):
    rows = world.ok("search_cards", q=q)["results"]
    return sum(r["qty"] for r in rows if r["printing_id"] == world.one["printing_id"])


def _log(world, copy_id):
    return mcp_world.query(
        world.db, "SELECT from_status, to_status FROM status_log WHERE collection_id = ? "
                  "ORDER BY id", (copy_id,))


def test_get_card_lists_the_callers_copies_with_their_deck_and_binder(world):
    copies = _copies(world, world.two)
    assert [c["copy_id"] for c in copies] == world.two["copy_ids"]
    for c in copies:
        assert (c["status"], c["deck_id"], c["deck_name"], c["binder_id"], c["reserved"]) == (
            "owned", None, None, None, False)
        assert {"finish", "condition", "binder_name"} <= set(c)
    deck = world.deck("Held")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.two)])
    held = [c for c in _copies(world, world.two) if c["reserved"]]
    assert [(c["deck_id"], c["deck_name"]) for c in held] == [(deck, "Held")]
    other = [c for c in _copies(world, world.two) if not c["reserved"]][0]
    binder = world.api("POST", "/api/binders", json={"name": "Shelf"})["id"]
    mcp_world.execute(world.db, "UPDATE collection SET binder_id = ? WHERE id = ?",
                      (binder, other["copy_id"]))
    again = {c["copy_id"]: c for c in _copies(world, world.two)}
    assert again[other["copy_id"]]["binder_name"] == "Shelf"


def test_get_card_names_the_cube_that_holds_a_copy(world):
    _hold_by_cube(world)
    held = {c["copy_id"]: c for c in _copies(world, world.one)}[world.one["copy_ids"][0]]
    assert (held["cube_name"], held["deck_id"], held["reserved"]) == ("Keeper", None, True)
    assert held["cube_id"] == world.ok("list_cubes")["cubes"][0]["id"]


def test_search_cards_narrows_to_cube_held_copies(world):
    _hold_by_cube(world)

    for term in ("is:cubed", "cube:Keeper"):
        (row,) = world.ok("search_cards", q=term)["results"]
        assert (row["printing_id"], row["qty"], row["cube_name"]) == (
            world.one["printing_id"], 1, "Keeper"), term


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


# --- one rule for status and deletion (sp-9vdre3) ---------------------------------

def _page(world, method, url, **kwargs):
    return world.client.request(
        method, url, headers={"Authorization": f"Bearer {world.tokens['alice']}"}, **kwargs)


def _dispose(world, copy_id, new_status, **body):
    return _page(world, "POST", f"/api/collection/{copy_id}/dispose",
                 json={"new_status": new_status, **body})


def _status(world, copy_id):
    ((status,),) = mcp_world.query(
        world.db, "SELECT status FROM collection WHERE id = ?", (copy_id,))
    return status


def _exists(world, copy_id):
    return bool(mcp_world.query(world.db, "SELECT 1 FROM collection WHERE id = ?", (copy_id,)))


def _hold_by_deck(world):
    deck = world.deck("Holder")
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    return "reserved by deck", "Holder"


def _hold_by_cube(world):
    cube = world.ok("create_cube", name="Keeper")["cube"]["id"]
    world.ok("set_cube_line", id=cube, oracle_id=_oracle(world, world.one), qty=1)
    world.ok("hold_cube_copies", id=cube, copy_ids=world.one["copy_ids"][:1])
    return "held by cube", "Keeper"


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


# --- add_copy (sp-3kk7gh) -------------------------------------------------------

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


# --- swap_deck_copy (sp-gjedhd) ----------------------------------------------------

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


# --- cubes (sp-oup11s) -------------------------------------------------------------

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
    edited = world.ok("set_cube_line", id=cube_id, oracle_id=a["oracle_id"], qty=3)["cube"]
    assert _cube_lines(edited)[a["oracle_id"]] == (3, None)
    cut = world.ok("set_cube_line", id=cube_id, oracle_id=b["oracle_id"], qty=0)["cube"]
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
        "set_code": "zcb", "no_basics": True,
        "qty": {"common": 2, "uncommon": 2, "rare": 1, "mythic": 1}}
    assert len(cube["changes"]) == 4
    with_basics = world.ok("build_cube_list", id=cube_id, set_code="zcb", no_basics=False,
                           qty={"common": 1, "uncommon": 1, "rare": 1, "mythic": 1})["cube"]
    assert _cube_lines(with_basics)["cu-b"] == (1, "zcb-cu-b")
    assert len(with_basics["lines"]) == 5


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


# --- a cube holds copies (sp-r3ahdj) -----------------------------------------------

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
    held = world.ok("hold_cube_copies", id=cube, copy_ids=ids)["cube"]
    assert [c["line"] for c in held["copies"]] == [oracle, None]
    cut = world.ok("set_cube_line", id=cube, oracle_id=oracle, qty=0)["cube"]
    assert cut["lines"] == [] and [c["line"] for c in cut["copies"]] == [None, None]
    assert world.ok("collection_summary")["reserved_copies"] == 2
    assert world.ok("release_cube_copies", id=cube, copy_ids=ids)["cube"]["copies"] == []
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


# --- a cube owns packs, each an ordinary deck (sp-077ppg) --------------------------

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


# --- a cube's view of each line (sp-w2a7a5) ----------------------------------------

def _oracle(world, card):
    return mcp_world.query(world.db, "SELECT oracle_id FROM printings WHERE printing_id = ?",
                           (card["printing_id"],))[0][0]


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


def _line(cube, oracle):
    return next(ln for ln in cube["lines"] if ln["oracle_id"] == oracle)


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
    held = world.ok("hold_cube_copies", id=cube_id, copy_ids=[ordered])["cube"]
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
    cut = world.ok("set_cube_line", id=cube_id, oracle_id=oracle, qty=0)["cube"]
    assert cut["lines"] == []
    assert [x["copy_id"] for x in cut["not_on_list"]] == ids
    assert [c["copy_id"] for c in cut["copies"]] == ids


# --- wishlist (sp-6wfyeb) ----------------------------------------------------------

def _wanted(world, card, **extra):
    """An add_wishlist entry naming one exact printing."""
    found = world.ok("get_card", printing_id=card["printing_id"])
    return {"name": card["name"], "set_code": found["set_code"],
            "collector_number": found["collector_number"], **extra}


def _wish(world, card=None, **extra):
    (entry,) = world.ok("add_wishlist", entries=[_wanted(world, card or world.two, **extra)])[
        "entries"]
    return entry


def _by_id(entries):
    return sorted(entries, key=lambda e: e["id"])


def _http(world, method, url, who="alice", **kwargs):
    return world.client.request(
        method, url, headers={"Authorization": f"Bearer {world.tokens[who]}"}, **kwargs)


def test_entries_added_in_one_call_are_listed_and_served_by_the_web(world):
    added = world.ok("add_wishlist", entries=[
        _wanted(world, world.two, priority=2, max_price=1.5, notes="for the cube"),
        {"name": world.one["name"]},
    ])["entries"]
    exact, any_printing = added
    assert (exact["printing_id"], exact["priority"], exact["max_price"], exact["notes"]) == (
        world.two["printing_id"], 2, 1.5, "for the cube")
    assert (any_printing["oracle_id"], any_printing["printing_id"]) == (
        world.one["oracle_id"], None)
    listed = world.ok("list_wishlist")["entries"]
    assert _by_id(listed) == _by_id(added)
    assert world.api("GET", "/api/wishlist") == listed
    assert [world.api("GET", f"/api/wishlist/{e['id']}") for e in added] == added


def test_list_wishlist_filters_as_the_web_does(world):
    first, second = _wish(world), _wish(world, world.one)
    world.ok("fulfill_wishlist_entry", id=first["id"])
    assert [e["id"] for e in world.ok("list_wishlist", fulfilled=False)["entries"]] == [second["id"]]
    assert [e["id"] for e in world.ok("list_wishlist", fulfilled=True)["entries"]] == [first["id"]]
    assert [e["id"] for e in world.ok("list_wishlist", name=world.one["name"])["entries"]] == [
        second["id"]]
    assert len(world.ok("list_wishlist", limit=1)["entries"]) == 1


@pytest.mark.parametrize("bad,why", [
    ({"name": "No Such Card At All"}, "No card found"),
    ({"name": "{name}", "set_code": "zzz"}, "No printing"),
    ({"name": "{name}", "collector_number": "1"}, "set_code"),
])
def test_one_bad_entry_refuses_the_whole_add(world, bad, why):
    bad = {**bad, "name": bad["name"].format(name=world.two["name"])}
    text = world.refused("add_wishlist", entries=[{"name": world.one["name"]}, bad])
    assert why in text and "entry 2" in text
    assert world.ok("list_wishlist")["entries"] == []


def test_the_web_add_refuses_a_printing_that_does_not_exist(world):
    body = {"name": world.two["name"], "set_code": "zzz"}
    assert _http(world, "POST", "/api/wishlist", json=body).status_code == 404
    bulk = world.api("POST", "/api/wishlist/bulk", json={"cards": [body]})
    assert bulk["added"] == [] and "No printing" in bulk["errors"][0]["error"]
    assert world.api("GET", "/api/wishlist") == []


def test_an_update_is_partial_and_read_back(world):
    entry = _wish(world, notes="old", max_price=3)
    changed = world.ok("update_wishlist_entry", id=entry["id"], priority=5, notes="new",
                       printing_id=None)["entry"]
    assert (changed["priority"], changed["notes"], changed["max_price"],
            changed["printing_id"]) == (5, "new", 3, None)
    assert world.ok("get_wishlist_entry", id=entry["id"])["entry"] == changed
    cleared = world.ok("update_wishlist_entry", id=entry["id"], notes="", max_price=None,
                       printing_id=world.two["printing_id"])["entry"]
    assert (cleared["notes"], cleared["max_price"], cleared["printing_id"], cleared["priority"]) == (
        None, None, world.two["printing_id"], 5)


def test_the_web_updates_an_entry_as_the_tool_does(world):
    entry = _wish(world)
    changed = world.api("PUT", f"/api/wishlist/{entry['id']}", json={"priority": 4})
    assert changed["priority"] == 4
    assert world.ok("get_wishlist_entry", id=entry["id"])["entry"] == changed


def test_the_web_bulk_add_returns_what_the_list_then_shows(world):
    body = world.api("POST", "/api/wishlist/bulk", json={"cards": [
        _wanted(world, world.two, max_price=2, notes="bulk"), {"name": world.one["name"]}]})
    assert body["errors"] == []
    assert _by_id(body["added"]) == _by_id(world.api("GET", "/api/wishlist"))
    assert [(e["printing_id"], e["max_price"], e["notes"]) for e in body["added"]] == [
        (world.two["printing_id"], 2, "bulk"), (None, None, None)]


@pytest.mark.parametrize("by_tool", [True, False])
def test_empty_notes_clear_and_an_empty_printing_id_is_refused(world, by_tool):
    entry = _wish(world, notes="old")
    url = f"/api/wishlist/{entry['id']}"
    if by_tool:
        world.ok("update_wishlist_entry", id=entry["id"], notes="")
        assert "unknown printing_id" in world.refused(
            "update_wishlist_entry", id=entry["id"], printing_id="")
    else:
        world.api("PUT", url, json={"notes": ""})
        assert _http(world, "PUT", url, json={"printing_id": ""}).status_code == 400
    after = world.api("GET", url)
    assert (after["notes"], after["printing_id"]) == (None, entry["printing_id"])


@pytest.mark.parametrize("change,why", [
    ({"printing_id": "no-such"}, "unknown printing_id"),
    ({"printing_id": "{other}"}, "another card"),
    ({"name": "x"}, "unknown key"),
])
def test_an_update_that_cannot_apply_changes_nothing(world, change, why):
    entry = _wish(world)
    change = {k: v.format(other=world.one["printing_id"]) for k, v in change.items()}
    assert why in world.refused("update_wishlist_entry", id=entry["id"], **change)
    r = _http(world, "PUT", f"/api/wishlist/{entry['id']}", json=change)
    assert r.status_code == 400 and why in r.json()["error"]
    assert world.ok("get_wishlist_entry", id=entry["id"])["entry"] == entry


@pytest.mark.parametrize("change", [
    {"priority": "high"}, {"priority": None}, {"max_price": "3"}, {"notes": 4}])
def test_the_web_update_refuses_a_value_of_the_wrong_type(world, change):
    entry = _wish(world)
    assert _http(world, "PUT", f"/api/wishlist/{entry['id']}", json=change).status_code == 400
    assert world.api("GET", f"/api/wishlist/{entry['id']}") == entry


def test_fulfilling_by_tool_leaves_what_fulfilling_on_the_web_leaves(world):
    by_tool, by_web = _wish(world), _wish(world)
    done = world.ok("fulfill_wishlist_entry", id=by_tool["id"])["entry"]
    world.api("POST", f"/api/wishlist/{by_web['id']}/fulfill")
    web = world.api("GET", f"/api/wishlist/{by_web['id']}")
    assert done["fulfilled_at"] and web["fulfilled_at"]
    ignored = {"id", "added_at", "fulfilled_at"}
    assert {k: v for k, v in done.items() if k not in ignored} == {
        k: v for k, v in web.items() if k not in ignored}
    assert world.api("GET", "/api/wishlist?fulfilled=false") == []


def test_a_deleted_entry_is_gone_from_the_list(world):
    entry, kept = _wish(world), _wish(world, world.one)
    assert world.ok("delete_wishlist_entry", id=entry["id"]) == {"deleted": entry["id"]}
    assert [e["id"] for e in world.ok("list_wishlist")["entries"]] == [kept["id"]]


@pytest.mark.parametrize("tool", ["get_wishlist_entry", "update_wishlist_entry",
                                  "fulfill_wishlist_entry", "delete_wishlist_entry"])
def test_another_tenants_wishlist_entry_and_an_unknown_one_are_not_found(world, tool):
    entry = _wish(world)
    for who, wid in (("bobby", entry["id"]), ("alice", 999999)):
        assert "wishlist entry not found" in world.refused(tool, who=who, id=wid)
    assert world.ok("get_wishlist_entry", id=entry["id"])["entry"] == entry


def test_the_web_answers_404_for_an_unknown_entry(world):
    assert _http(world, "GET", "/api/wishlist/999999").status_code == 404
    assert _http(world, "PUT", "/api/wishlist/999999", json={"priority": 1}).status_code == 404


# --- orders ----------------------------------------------------------------------

def _order_line(card, **extra):
    return {"printing_id": card["printing_id"], "finish": "nonfoil", **extra}


def _order(world, **fields):
    """One order with two lines: one copy of one card, two of another."""
    return world.ok("create_order", lines=[
        _order_line(world.one, price=1.5),
        _order_line(world.two, qty=2, condition="Lightly Played")], **fields)


def _statuses(world, order_id):
    return {c["copy_id"]: c["status"]
            for c in world.ok("get_order", id=order_id)["copies"]}


def test_create_order_adds_ordered_copies_that_the_orders_page_lists(world):
    created = _order(world, order_number="A-1", seller_name="Shop", total=4.0)
    order_id = created["order"]["id"]
    assert (created["order"]["order_number"], created["order"]["total"]) == ("A-1", 4.0)
    assert sorted((c["printing_id"], c["finish"], c["condition"], c["status"],
                   c["purchase_price"]) for c in created["copies"]) == sorted([
        (world.one["printing_id"], "nonfoil", "Near Mint", "ordered", 1.5),
        (world.two["printing_id"], "nonfoil", "Lightly Played", "ordered", None),
        (world.two["printing_id"], "nonfoil", "Lightly Played", "ordered", None)])
    ids = [c["copy_id"] for c in created["copies"]]
    assert mcp_world.query(
        world.db, f"SELECT DISTINCT order_id FROM collection WHERE id IN ({ids[0]},"
                  f"{ids[1]},{ids[2]})") == [(order_id,)]
    assert world.ok("get_order", id=order_id) == created
    (listed,) = world.api("GET", "/api/orders")
    assert (listed["id"], listed["card_count"], listed["ordered_count"]) == (order_id, 3, 3)
    assert world.ok("list_orders") == {"orders": [listed]}


@pytest.mark.parametrize("line,message", [
    ({"printing_id": "nope"}, "unknown printing_id"),
    ({"finish": "etched"}, "is not offered"),
])
def test_a_refused_order_line_creates_nothing(world, line, message):
    good = _order_line(world.one)
    before = mcp_world.query(world.db, "SELECT COUNT(*) FROM collection")
    assert message in world.refused("create_order", lines=[good, {**good, **line}])
    assert world.ok("list_orders") == {"orders": []}
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM collection") == before


def test_create_order_refuses_an_order_already_recorded(world):
    order_id = _order(world, order_number="A-1", seller_name="Shop")["order"]["id"]
    message = world.refused(
        "create_order", order_number="A-1", seller_name="Shop",
        lines=[_order_line(world.one)])
    assert f"order {order_id}" in message and "add_order_copies" in message
    assert len(world.ok("list_orders")["orders"]) == 1
    _order(world, order_number="A-1", seller_name="Another shop")  # control


def test_receive_order_with_one_copy_id_receives_only_that_copy(world):
    created = _order(world)
    order_id = created["order"]["id"]
    first, *rest = sorted(c["copy_id"] for c in created["copies"])
    result = world.ok("receive_order", id=order_id, copy_ids=[first])
    assert result["received"] == 1
    assert _statuses(world, order_id) == {first: "owned", **dict.fromkeys(rest, "ordered")}
    assert {c["copy_id"]: c["status"] for c in result["copies"]} == _statuses(world, order_id)


def test_receive_order_without_copy_ids_receives_them_all(world):
    order_id = _order(world)["order"]["id"]
    assert world.ok("receive_order", id=order_id)["received"] == 3
    assert set(_statuses(world, order_id).values()) == {"owned"}
    assert world.ok("receive_order", id=order_id)["received"] == 0


def test_update_order_is_partial_and_get_order_returns_the_new_values(world):
    order_id = _order(world, seller_name="Shop", notes="n")["order"]["id"]
    updated = world.ok("update_order", id=order_id, estimated_delivery="2026-12-20",
                       notes="")
    assert world.ok("get_order", id=order_id) == updated
    order = updated["order"]
    assert (order["estimated_delivery"], order["notes"], order["seller_name"]) == (
        "2026-12-20", None, "Shop")
    assert "unknown key 'status'" in world.refused("update_order", id=order_id, status="x")


def test_add_order_copies_adds_ordered_copies_to_the_order(world):
    order_id = _order(world)["order"]["id"]
    result = world.ok("add_order_copies", id=order_id,
                      lines=[_order_line(world.other, price=2)])
    assert len(result["copies"]) == 4
    assert set(_statuses(world, order_id).values()) == {"ordered"}


def _cube_wanting(world, card, qty=3):
    cube_id = world.ok("create_cube", name="Buying")["cube"]["id"]
    oracle = _oracle(world, card)
    world.ok("set_cube_line", id=cube_id, oracle_id=oracle, qty=qty)
    return cube_id, oracle


def _order_rows(world):
    return [mcp_world.query(world.db, f"SELECT * FROM {t} ORDER BY 1")
            for t in ("orders", "batches", "collection", "cube_copies")]


def _assert_cube_holds_on_order(world, cube_id, oracle, ids):
    cube = world.ok("get_cube", id=cube_id)["cube"]
    assert sorted(c["copy_id"] for c in cube["copies"]) == sorted(ids)
    line = _line(cube, oracle)
    assert line["counts"]["held_on_order"] == len(ids)
    assert sorted(c["copy_id"] for c in line["held_on_order"]) == sorted(ids)
    assert {_status(world, i) for i in ids} == {"ordered"}


def test_create_order_with_a_cube_has_the_cube_hold_every_copy_it_creates(world):
    cube_id, oracle = _cube_wanting(world, world.two)
    created = world.ok("create_order", cube_id=cube_id,
                       lines=[_order_line(world.two, qty=2)])
    ids = [c["copy_id"] for c in created["copies"]]
    assert len(ids) == 2
    _assert_cube_holds_on_order(world, cube_id, oracle, ids)


def test_add_order_copies_with_a_cube_has_the_cube_hold_only_the_new_copies(world):
    cube_id, oracle = _cube_wanting(world, world.two)
    order = _order(world)
    order_id = order["order"]["id"]
    before = {c["copy_id"] for c in order["copies"]}
    result = world.ok("add_order_copies", id=order_id, cube_id=cube_id,
                      lines=[_order_line(world.two, qty=2)])
    added = [c["copy_id"] for c in result["copies"] if c["copy_id"] not in before]
    assert len(added) == 2
    _assert_cube_holds_on_order(world, cube_id, oracle, added)


@pytest.mark.parametrize("name", ["create_order", "add_order_copies"])
def test_an_order_for_an_unknown_cube_is_refused_and_writes_nothing(world, name):
    extra = {"id": _order(world)["order"]["id"]} if name == "add_order_copies" else {}
    before = _order_rows(world)
    message = world.refused(name, cube_id=999, lines=[_order_line(world.one)], **extra)
    assert "cube 999" in message
    assert _order_rows(world) == before


def test_the_orders_page_add_card_and_add_order_copies_make_the_same_copy(world):
    order_id = _order(world)["order"]["id"]
    printing = world.other["printing_id"]
    web = world.api("POST", f"/api/orders/{order_id}/add-card",
                    json={"printing_id": printing, "purchase_price": 2.0})["id"]
    result = world.ok("add_order_copies", id=order_id,
                      lines=[_order_line(world.other, price=2.0)])
    copies = {c["copy_id"]: c for c in result["copies"] if c["printing_id"] == printing}
    (tool,) = set(copies) - {web}
    assert {**copies[tool], "copy_id": web, "acquired_at": None} == {
        **copies[web], "acquired_at": None}


@pytest.mark.parametrize("url,body,status", [
    ("/api/orders/999/add-card", {"printing_id": "x"}, 404),
    ("/api/orders/{order}/add-card", {"printing_id": "nope"}, 400),
])
def test_add_card_to_an_unknown_order_or_printing_adds_no_copy(world, url, body, status):
    order_id = _order(world)["order"]["id"]
    before = mcp_world.query(world.db, "SELECT COUNT(*) FROM collection")
    r = world.client.post(url.format(order=order_id), json=body,
                          headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert r.status_code == status, r.text
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM collection") == before


def test_delete_order_refuses_while_copies_are_ordered_and_names_how_many(world):
    created = _order(world)
    order_id = created["order"]["id"]
    world.ok("receive_order", id=order_id, copy_ids=[created["copies"][0]["copy_id"]])
    message = world.refused("delete_order", id=order_id)
    assert "2 copies still ordered" in message
    assert len(world.ok("get_order", id=order_id)["copies"]) == 3


def test_delete_order_keeps_the_copies_that_arrived(world):
    created = _order(world)
    order_id = created["order"]["id"]
    ids = sorted(c["copy_id"] for c in created["copies"])
    world.ok("receive_order", id=order_id, copy_ids=ids[:1])
    for copy_id in ids[1:]:
        world.ok("delete_copy", copy_id=copy_id)
    assert world.ok("delete_order", id=order_id) == {"deleted": order_id}
    assert world.ok("list_orders") == {"orders": []}
    assert mcp_world.query(
        world.db, "SELECT status, order_id FROM collection WHERE id = ?",
        (ids[0],)) == [("owned", None)]
    # The order's batch survives it, holding the copy that arrived.
    assert mcp_world.query(world.db, "SELECT order_id, card_count FROM batches") == [(None, 1)]


ORDER_BY_ID = [
    ("get_order", {}), ("update_order", {"notes": "x"}), ("receive_order", {}),
    ("add_order_copies", {"lines": [{"printing_id": "x"}]}), ("delete_order", {}),
]


@pytest.mark.parametrize("name,extra", ORDER_BY_ID)
def test_an_unknown_order_is_refused(world, name, extra):
    assert "order not found" in world.refused(name, id=999, **extra)


@pytest.mark.parametrize("name,extra", ORDER_BY_ID)
def test_another_tenants_order_is_unknown(world, name, extra):
    order_id = _order(world)["order"]["id"]
    before = world.ok("get_order", id=order_id)
    assert world.ok("list_orders", who="bobby") == {"orders": []}
    assert "order not found" in world.refused(name, who="bobby", id=order_id, **extra)
    assert world.ok("get_order", id=order_id) == before  # control


@pytest.mark.parametrize("name,arguments", [
    ("create_order", {}),
    ("create_order", {"lines": []}),
    ("create_order", {"lines": [{"qty": 1}]}),
    ("add_order_copies", {"id": 1, "lines": [{"printing_id": "x", "qty": 0}]}),
    ("receive_order", {"id": 1, "copy_ids": []}),
])
def test_bad_order_arguments_are_a_json_rpc_error(world, name, arguments):
    body = world.rpc("tools/call", {"name": name, "arguments": arguments})
    assert body["error"]["code"] == INVALID_PARAMS, body


def _order_batches(world, order_id):
    """Each batch of an order: its stored count, and the copies actually filed under it."""
    return mcp_world.query(
        world.db, "SELECT b.card_count, (SELECT COUNT(*) FROM collection c WHERE "
                  "c.batch_id = b.id) FROM batches b WHERE b.order_id = ? "
                  "AND b.batch_type = 'order'", (order_id,))


def test_a_tool_made_order_files_its_copies_in_the_orders_batch(world):
    order_id = _order(world, order_number="A-1", seller_name="Shop")["order"]["id"]
    assert _order_batches(world, order_id) == [(3, 3)]
    world.ok("add_order_copies", id=order_id, lines=[_order_line(world.other)])
    assert _order_batches(world, order_id) == [(4, 4)]
    assert "Order A-1 (Shop)" in [b["name"] for b in world.api("GET", "/api/batches?type=order")]


def test_the_orders_page_edit_is_partial_and_an_unknown_order_is_404(world):
    order_id = _order(world, seller_name="Shop")["order"]["id"]
    before = world.ok("get_order", id=order_id)["order"]
    world.api("PUT", f"/api/orders/{order_id}", json={"notes": "late"})
    assert world.ok("get_order", id=order_id)["order"] == {**before, "notes": "late"}
    r = world.client.put("/api/orders/999", json={"notes": "x"},
                         headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert r.status_code == 404, r.text


# --- sets, set browse, boosters --------------------------------------------------

def _set_of(world, card):
    return world.ok("get_card", printing_id=card["printing_id"])["set_code"]


def test_list_sets_reports_the_sets_pages_counts(world):
    sets = world.ok("list_sets")["sets"]
    assert sets == world.api("GET", "/api/sets/index")
    code = _set_of(world, world.two)
    row = next(s for s in sets if s["set_code"] == code)
    assert row["owned_all"] >= 1 and row["total_all"] > row["owned_all"]


def test_list_sets_names_every_set_and_product_a_booster_can_be_opened_from(world):
    booster_sets = world.ok("list_sets")["booster_sets"]
    assert [{"code": s["code"], "name": s["name"]} for s in booster_sets] \
        == world.api("GET", "/api/sets")
    fdn = next(s for s in booster_sets if s["code"] == "fdn")
    assert fdn["products"] == sorted(world.api("GET", "/api/products?set=fdn"))


def test_set_completion_and_owned_counts_are_the_callers_own(world, migrated_fixture_db):
    code = _set_of(world, world.two)
    # bobby gets the same catalogue and no copies.
    for sibling in paths.tenant_sqlite_siblings(world.ids["bobby"]):
        sibling.unlink(missing_ok=True)
    shutil.copyfile(migrated_fixture_db, paths.tenant_db_file(world.ids["bobby"]))

    row = next(s for s in world.ok("list_sets", who="bobby")["sets"] if s["set_code"] == code)
    assert row["owned_all"] == 0 and row["total_all"] > 0
    found = world.ok("get_set_cards", who="bobby", set_code=code, limit=1000)
    assert found["owned_all"] == 0
    assert found["rows"] and all(card["qty"] == 0 for card in found["rows"])


def test_get_set_cards_serves_set_browse_with_owned_counts_per_finish(world):
    code = _set_of(world, world.two)
    found = world.ok("get_set_cards", set_code=code.upper(), limit=1000)
    assert found == world.api("GET", f"/api/set-browse/{code}?limit=1000")
    card = next(c for c in found["rows"] if c["printing_id"] == world.two["printing_id"])
    assert card["qty"] == 2 and {"finish": "nonfoil", "qty": 2} in card["owned"]
    row = next(s for s in world.ok("list_sets")["sets"] if s["set_code"] == code)
    assert (row["owned_all"], row["total_all"]) == (found["owned_all"], found["total_all"])


def test_get_set_cards_takes_the_pages_view_and_paging(world):
    code = _set_of(world, world.two)
    found = world.ok("get_set_cards", set_code=code, filter="have", sort="name",
                     order="desc", sections=["base", "extended"], limit=1, offset=1)
    assert found == world.api(
        "GET", f"/api/set-browse/{code}?filter=have&sort=name&order=desc"
               "&sections=base,extended&limit=1&offset=1")
    # 1.0 is a JSON Schema integer, so the schema lets it through to the page's parser.
    assert found == world.ok("get_set_cards", set_code=code, filter="have", sort="name",
                             order="desc", sections=["base", "extended"], limit=1.0, offset=1.0)
    assert "not cached" in world.refused("get_set_cards", set_code="zzz")
    assert "alphanumeric" in world.refused("get_set_cards", set_code="a/b")


def test_generate_booster_returns_a_whole_pack_with_the_callers_owned_counts(world):
    pack = world.ok("generate_booster", set_code="FDN", product="play", seed=7)
    variants = world.ok("get_booster_sheets", set_code="fdn", product="play")["variants"]
    variant = next(v for v in variants if v["index"] == pack["variant_index"])
    assert len(pack["cards"]) == sum(variant["contents"].values())
    assert all(card["owned_qty"] == 0 for card in pack["cards"])

    drawn = pack["cards"][0]["printing_id"]
    finish = world.ok("get_card", printing_id=drawn)["finishes"]
    world.ok("add_copy", printing_id=drawn, finish=json.loads(finish)[0], qty=2)
    again = world.ok("generate_booster", set_code="fdn", product="play", seed=7)
    assert [c["owned_qty"] for c in again["cards"] if c["printing_id"] == drawn][0] == 2
    http = world.api("POST", "/api/generate",
                     json={"set_code": "fdn", "product": "play", "seed": 7})
    assert again["cards"] == http["cards"]
    theirs = world.ok("generate_booster", who="bobby", set_code="fdn", product="play", seed=7)
    assert all(card["owned_qty"] == 0 for card in theirs["cards"])


def test_get_booster_sheets_returns_what_the_sheets_page_reads(world):
    sheets = world.ok("get_booster_sheets", set_code="fdn", product="play")
    served = world.api("GET", "/api/sheets?set=fdn&product=play")
    # The sheets are gathered from a set, so their key order is not part of either answer.
    assert sheets == served and sheets["sheets"] and sheets["variants"]


@pytest.mark.parametrize("tool", ["generate_booster", "get_booster_sheets"])
def test_a_booster_that_does_not_exist_is_refused_naming_what_does(world, tool):
    assert "play" in world.refused(tool, set_code="fdn", product="jumbo")
    unknown = world.refused(tool, set_code="zzz", product="play")
    assert "no booster data" in unknown and "booster_sets" in unknown


# --- sealed ----------------------------------------------------------------------

BUNDLE = "ec99d990-704c-5ad3-ae7f-f1dbc5fd5ceb"  # Bloomburrow Bundle: cards and sub-products


def _add_sealed(world, **extra):
    return world.ok("add_sealed", sealed_product_uuid=BUNDLE, **extra)["entry"]


def _entry_status(world, entry_id):
    return world.ok("get_sealed", id=entry_id)["entry"]["status"]


def test_search_sealed_products_finds_a_product_and_get_sealed_product_has_its_contents(world):
    found = world.ok("search_sealed_products", q="bloomburrow bundle")["products"]
    assert BUNDLE in [p["uuid"] for p in found]
    assert found == world.api("GET", "/api/sealed/products?q=bloomburrow+bundle")
    by_set = world.ok("search_sealed_products", set_code="blb")["products"]
    assert by_set == world.api("GET", "/api/sealed/products?set_code=blb")
    got = world.ok("get_sealed_product", uuid=BUNDLE)
    assert got["product"] == world.api("GET", f"/api/sealed/products/{BUNDLE}")
    assert got["contents"] == world.api("GET", f"/api/sealed/products/{BUNDLE}/contents")
    assert got["contents"]["openable"]
    assert "give q or set_code" in world.refused("search_sealed_products")
    assert "not found" in world.refused("get_sealed_product", uuid="nothing")


def test_add_sealed_is_listed_with_the_totals_the_stats_route_reports(world):
    entry = _add_sealed(world, quantity=2, purchase_price=20.0, notes="shelf")
    listed = world.ok("list_sealed")
    assert listed["entries"] == world.api("GET", "/api/sealed/collection")
    assert [e["id"] for e in listed["entries"]] == [entry["id"]]
    assert listed["totals"] == world.api("GET", "/api/sealed/collection/stats")
    assert listed["totals"]["total_quantity"] == 2
    assert listed["totals"]["total_cost"] == 40.0
    assert world.ok("list_sealed", status="sold")["entries"] == []
    assert world.ok("list_sealed", who="bobby")["entries"] == []
    assert "not found" in world.refused("add_sealed", sealed_product_uuid="nothing")


def test_update_sealed_changes_only_what_is_given(world):
    entry = _add_sealed(world, purchase_price=20.0, seller_name="LGS", notes="shelf")
    world.ok("update_sealed", id=entry["id"], quantity=3, condition="Damaged", notes=None)
    got = world.ok("get_sealed", id=entry["id"])["entry"]
    assert (got["quantity"], got["condition"], got["notes"]) == (3, "Damaged", None)
    assert (got["purchase_price"], got["seller_name"]) == (20.0, "LGS")
    assert "unknown key 'status'" in world.refused("update_sealed", id=entry["id"], status="sold")
    assert "not found" in world.refused("update_sealed", id=999999, quantity=1)


def test_dispose_sealed_leaves_what_the_pages_dispose_leaves(world):
    mine, pages = _add_sealed(world, quantity=3), _add_sealed(world, quantity=3)
    world.ok("dispose_sealed", ids=[mine["id"]], status="sold", sale_price=25.0, quantity=1)
    world.api("POST", f"/api/sealed/collection/{pages['id']}/dispose",
              json={"new_status": "sold", "sale_price": 25.0, "quantity": 1})
    entries = world.ok("list_sealed")["entries"]
    split = sorted((e["status"], e["quantity"], e["sale_price"]) for e in entries)
    assert split == [("owned", 2, None)] * 2 + [("sold", 1, 25.0)] * 2
    refusal = world.refused("dispose_sealed", ids=[mine["id"]], status="owned")
    assert "Cannot transition from 'owned' to 'owned'" in refusal
    assert "not found" in world.refused("dispose_sealed", ids=[999999], status="sold")


def test_dispose_sealed_of_several_skips_the_ones_that_cannot_move(world):
    first, second = _add_sealed(world), _add_sealed(world)
    world.ok("dispose_sealed", ids=[second["id"]], status="gifted")
    done = world.ok("dispose_sealed", ids=[first["id"], second["id"], 999999], status="listed")
    assert done == {"disposed": [first["id"]], "skipped": [second["id"], 999999]}
    assert _entry_status(world, first["id"]) == "listed"
    assert _entry_status(world, second["id"]) == "gifted"
    assert "one entry" in world.refused(
        "dispose_sealed", ids=[first["id"], second["id"]], status="sold", quantity=1)
    assert _entry_status(world, first["id"]) == "listed"


def test_delete_sealed_removes_the_entry(world):
    entry = _add_sealed(world)
    assert world.ok("delete_sealed", id=entry["id"]) == {"deleted": entry["id"]}
    assert world.ok("list_sealed")["entries"] == []
    assert "not found" in world.refused("get_sealed", id=entry["id"])
    assert "not found" in world.refused("delete_sealed", id=entry["id"])


def _copies_of_batch(world, batch_id):
    return Counter(mcp_world.query(
        world.db, "SELECT printing_id, finish, condition, status, source FROM collection "
                  "WHERE batch_id = ?", (batch_id,)))


def _sealed_rows(world, after):
    return Counter(mcp_world.query(
        world.db, "SELECT sealed_product_uuid, quantity, status, source, notes "
                  "FROM sealed_collection WHERE id > ?", (after,)))


def test_open_sealed_adds_what_the_pages_open_adds(world):
    first = _add_sealed(world)
    mine = world.ok("open_sealed", sealed_product_uuid=BUNDLE, condition="Lightly Played")
    assert mine["cards_added"] > 1 and mine["sealed_added"] > 0 and mine["errors"] == []
    assert _entry_status(world, first["id"]) == "opened"
    mine_sealed = _sealed_rows(world, first["id"])

    second = _add_sealed(world)
    pages = world.api("POST", "/api/sealed/open", json={
        "sealed_product_uuid": BUNDLE, "condition": "Lightly Played"})
    assert _copies_of_batch(world, mine["batch_id"]) == _copies_of_batch(world, pages["batch_id"])
    assert sum(_copies_of_batch(world, mine["batch_id"]).values()) == mine["cards_added"]
    assert mine_sealed == _sealed_rows(world, second["id"])


def test_open_sealed_records_an_untracked_product_only_when_asked(world):
    world.ok("open_sealed", sealed_product_uuid=BUNDLE)
    assert [e for e in world.ok("list_sealed")["entries"]
            if e["sealed_product_uuid"] == BUNDLE] == []
    world.ok("open_sealed", sealed_product_uuid=BUNDLE, track_in_sealed=True,
             purchase_price=30.0)
    [tracked] = [e for e in world.ok("list_sealed")["entries"]
                 if e["sealed_product_uuid"] == BUNDLE]
    assert (tracked["status"], tracked["purchase_price"]) == ("opened", 30.0)


@pytest.mark.parametrize("wrong", ["absent", "another_product", "not_owned"])
def test_open_sealed_of_an_entry_that_is_not_that_owned_product_adds_nothing(world, wrong):
    entry = _add_sealed(world)
    uuid, entry_id = BUNDLE, entry["id"]
    if wrong == "absent":
        entry_id = 999999
    elif wrong == "another_product":
        uuid = "3c98d1d5-738b-5b9a-8f09-0d78e9085786"
    else:
        world.ok("dispose_sealed", ids=[entry_id], status="sold")
    before = mcp_world.query(world.db, "SELECT COUNT(*) FROM collection")
    world.refused("open_sealed", sealed_product_uuid=uuid, sealed_collection_id=entry_id)
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM collection") == before


def test_the_sealed_routes_keep_their_status_codes_and_bodies(world):
    def answer(method, url, **kwargs):
        r = world.client.request(
            method, url, headers={"Authorization": f"Bearer {world.tokens['alice']}"}, **kwargs)
        return r.status_code, r.json()

    assert answer("POST", "/api/sealed/collection", json={}) == (
        400, {"error": "sealed_product_uuid required"})
    assert answer("GET", "/api/sealed/products/nothing") == (
        404, {"error": "Sealed product 'nothing' not found"})
    status, added = answer("POST", "/api/sealed/collection",
                           json={"sealed_product_uuid": BUNDLE, "quantity": 2})
    assert (status, added["quantity"], added["status"]) == (200, 2, "owned")
    url = f"/api/sealed/collection/{added['id']}"
    assert answer("PUT", url, json={"notes": "shelf"}) == (200, {"ok": True})
    assert _entry_status(world, added["id"]) == "owned"
    assert world.ok("get_sealed", id=added["id"])["entry"]["notes"] == "shelf"
    assert answer("PUT", "/api/sealed/collection/999999", json={}) == (
        404, {"error": "Not found"})
    assert answer("DELETE", url + "?confirm=true") == (200, {"ok": True})


JUMPSTART_PACK = "4498a9bc-294c-5036-91e5-031880296db8"  # Foundations Jumpstart Booster Pack


def test_get_sealed_product_names_a_jumpstart_boosters_themes(world):
    got = world.ok("get_sealed_product", uuid=JUMPSTART_PACK)
    assert got["jumpstart_themes"] == world.api(
        "GET", "/api/precons/decks?set_code=j25&kind=jumpstart")
    assert "jumpstart_themes" not in world.ok("get_sealed_product", uuid=BUNDLE)


def test_open_sealed_cracks_a_jumpstart_booster_as_the_page_does(world):
    mine, pages = (world.ok("add_sealed", sealed_product_uuid=JUMPSTART_PACK)["entry"]
                   for _ in range(2))
    cracked = world.ok(
        "open_sealed", sealed_product_uuid=JUMPSTART_PACK, sealed_collection_id=mine["id"],
        deck_name="Angels (1)", condition="Lightly Played")
    theirs = world.api("POST", "/api/sealed/jumpstart-crack", json={
        "sealed_collection_id": pages["id"], "deck_name": "Angels (1)", "set_code": "j25",
        "condition": "Lightly Played"})
    assert (cracked["theme"], cracked["cards_added"]) == ("Angels", theirs["cards_added"])
    assert _copies_of_batch(world, cracked["batch_id"]) == _copies_of_batch(
        world, theirs["batch_id"])
    assert _entry_status(world, mine["id"]) == _entry_status(world, pages["id"]) == "opened"
    assert "not an owned entry" in world.refused(
        "open_sealed", sealed_product_uuid=JUMPSTART_PACK, sealed_collection_id=mine["id"],
        deck_name="Angels (1)")


def test_open_sealed_of_a_theme_needs_the_entry_and_a_known_theme(world):
    entry = world.ok("add_sealed", sealed_product_uuid=JUMPSTART_PACK)["entry"]
    assert "sealed_collection_id" in world.refused(
        "open_sealed", sealed_product_uuid=JUMPSTART_PACK, deck_name="Angels (1)")
    assert "No Jumpstart deck" in world.refused(
        "open_sealed", sealed_product_uuid=JUMPSTART_PACK, sealed_collection_id=entry["id"],
        deck_name="Nothing")
    assert _entry_status(world, entry["id"]) == "owned"


def test_search_sealed_products_narrows_by_category_before_the_limit(world):
    found = world.ok("search_sealed_products", q="jumpstart", category="booster_pack", limit=1)
    assert [p["uuid"] for p in found["products"]] == [JUMPSTART_PACK]


def test_update_sealed_clears_the_optional_fields_only(world):
    entry = _add_sealed(world, purchase_price=20.0, notes="shelf")
    world.ok("update_sealed", id=entry["id"], purchase_price=None, notes="")
    got = world.ok("get_sealed", id=entry["id"])["entry"]
    assert (got["purchase_price"], got["notes"]) == (None, None)
    for field in ("quantity", "condition"):
        body = world.rpc("tools/call", {"name": "update_sealed",
                                        "arguments": {"id": entry["id"], field: None}})
        assert body["error"]["code"] == INVALID_PARAMS, field


# --- one copy, as Card detail and Collection's modal work on it (sp-dbs2ws) --------

def _copy(world, card, copy_id):
    (copy,) = [c for c in _copies(world, card) if c["copy_id"] == copy_id]
    return copy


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

# --- boxes ----------------------------------------------------------------------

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
