"""The card search and card detail tools on /mcp."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import json
from contextlib import closing
from urllib.parse import quote

import pytest

from mtg_collector.db.connection import open_connection
from mtg_collector.db.models import (
    Binder,
    BinderRepository,
    CollectionEntry,
    CollectionRepository,
)
from mtg_collector.search.keywords import offered_keywords
from tests import mcp_world
from tests.mcp_world import (  # noqa: F401 (fixtures)
    INVALID_PARAMS,
    _copies,
    _hold_by_cube,
    provider,
    template,
    world,
)

EXPECTED_TOOLS = {
    "search_cards", "query_help", "get_card", "get_cards",
}


def test_search_cards_pages_with_next_cursor(world):
    first = world.ok("search_cards", q="t:creature", limit=1)
    assert len(first["results"]) == 1 and first["next_cursor"]
    second = world.ok("search_cards", q="t:creature", limit=1, cursor=first["next_cursor"])
    assert second["results"] and second["results"] != first["results"]
    assert world.ok("search_cards", who="bobby", q="t:creature")["results"] == []


def _own(world, copies):
    """Put `copies` nonfoil copies of a printing alice has none of in her collection."""
    (printing,) = _flavored(world, 1)
    conn = open_connection(str(world.db))
    with closing(conn):
        repo = CollectionRepository(conn)
        ids = [repo.add(CollectionEntry(
            id=None, printing_id=printing["printing_id"], finish="nonfoil", source="test"))
            for _ in range(copies)]
        conn.commit()
    return printing, ids


def test_a_mixed_row_lists_each_place_and_its_count_largest_first(world):
    printing, ids = _own(world, 4)
    conn = open_connection(str(world.db))
    with closing(conn):
        binders = BinderRepository(conn)
        small = binders.add(Binder(id=None, name="alpha binder"))
        large = binders.add(Binder(id=None, name="zulu binder"))
        binders.add_cards(small, ids[:1])
        binders.add_cards(large, ids[1:3])
        conn.commit()

    row = _row(world, printing)

    assert row["location"]["kind"] == "mixed"
    assert row["location"].get("places") == [
        {"kind": "binder", "id": large, "name": "zulu binder", "count": 2},
        {"kind": "binder", "id": small, "name": "alpha binder", "count": 1},
        {"kind": "unassigned", "id": None, "name": "Unassigned", "count": 1},
    ]
    assert sum(p["count"] for p in row["location"]["places"]) == row["qty"] == 4
    tools = world.rpc("tools/list")["result"]["tools"]
    description = next(t for t in tools if t["name"] == "search_cards")["description"]
    assert "places" in description


def test_a_row_held_in_one_place_lists_no_places(world):
    printing, _ = _own(world, 2)

    assert _row(world, printing)["location"] == {
        "kind": "unassigned", "id": None, "name": "Unassigned"}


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
    entries = offered_keywords()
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
    assert not {"face1_power", "face1_toughness"} & set(card)  # the back is a land
    instant = world.ok("get_card", set="FDN", collector_number="188")
    assert instant["type_line"] == "Instant" and instant["oracle_text"]
    assert not {"power", "toughness"} & set(instant)


def test_a_card_with_two_spells_on_one_face_carries_each(world):
    room = world.ok("get_card", set="DSK", collector_number="43")
    assert [(f["name"], f["mana_cost"], f["type_line"]) for f in room["faces"]] == [
        ("Bottomless Pool", "{U}", "Enchantment — Room"), ("Locker Room", "{4}{U}", "Enchantment — Room")]
    assert room["oracle_text"] == "\n//\n".join(f["oracle_text"] for f in room["faces"])
    assert "faces" not in world.ok("get_card", set="LCI", collector_number="88")


def test_each_face_carries_its_own_stats(world):
    card = world.ok("get_card", set="FIN", collector_number="398")
    assert (card["power"], card["toughness"]) == ("4", "5")
    assert (card["face1_power"], card["face1_toughness"]) == ("5", "7")
    walker = world.ok("get_card", set="MH3", collector_number="237")
    assert walker["face1_loyalty"] == "3" and "loyalty" not in walker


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
        for field in (*RULES_FIELDS, "loyalty", "defense", "face1_power", "face1_loyalty"):
            assert field in tools[name], (name, field)
    assert "line holding //" in tools["get_deck"]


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


def _flavored(world, count):
    """Printings nobody holds that have flavor text stored, with that text."""
    rows = mcp_world.query(
        world.db,
        "SELECT printing_id, set_code, collector_number, flavor_text FROM printings p "
        "WHERE flavor_text != '' AND finishes LIKE '%\"nonfoil\"%' AND NOT EXISTS "
        "(SELECT 1 FROM collection c WHERE c.printing_id = p.printing_id) "
        "ORDER BY set_code, collector_number LIMIT ?", (count,))
    assert len(rows) == count
    return [dict(zip(("printing_id", "set", "cn", "text"), row, strict=True)) for row in rows]


def _row(world, printing, *terms):
    q = " ".join((*terms, f"s:{printing['set']}", f"cn:{printing['cn']}"))
    (row,) = [r for r in world.ok("search_cards", q=q)["results"]
              if r["printing_id"] == printing["printing_id"]]
    return row


def test_every_card_read_returns_the_printings_flavor_text(world):
    (printing,) = _flavored(world, 1)
    pid, text = printing["printing_id"], printing["text"]
    assert world.ok("get_card", printing_id=pid)["flavor_text"] == text
    assert world.ok("get_cards", ids=[pid])["cards"][pid]["flavor_text"] == text
    for url in (f"/api/card/{pid}",
                f"/api/card/by-set-cn?set={printing['set']}&cn={printing['cn']}"):
        assert world.api("GET", url)["flavor_text"] == text, url


def test_search_cards_returns_flavor_text_for_owned_and_unowned_printings(world):
    owned, unowned = _flavored(world, 2)
    world.ok("add_copy", printing_id=owned["printing_id"], finish="nonfoil")
    assert _row(world, owned)["flavor_text"] == owned["text"]
    row = _row(world, unowned, "is:unowned")
    assert row["owned"] is False
    assert row["flavor_text"] == unowned["text"]
    query = f"is:unowned s:{unowned['set']} cn:{unowned['cn']}"
    (served,) = [r for r in world.api("GET", f"/api/collection?q={quote(query)}")["rows"]
                 if r["printing_id"] == unowned["printing_id"]]
    assert served["flavor_text"] == unowned["text"]


@pytest.mark.parametrize(("term", "holds"), [
    ("frame:2015", lambda frame, effects: frame == "2015"),
    ("frame:showcase", lambda frame, effects: "showcase" in effects),
    ("frame:inverted", lambda frame, effects: "inverted" in effects),
    ("is:inverted", lambda frame, effects: "inverted" in effects),
    ("-frame:showcase", lambda frame, effects: "showcase" not in effects),
])
def test_search_cards_narrows_by_frame(world, term, holds):
    rows = world.ok("search_cards", q=f"is:unowned s:fdn {term}", limit=50)["results"]
    assert rows
    for row in rows:
        ((frame,),) = mcp_world.query(
            world.db, "SELECT json_extract(raw_json, '$.frame') FROM printings "
            "WHERE printing_id = ?", (row["printing_id"],))
        assert holds(frame, json.loads(row["frame_effects"] or "[]")), row["name"]


@pytest.mark.parametrize("stored", [None, ""])
def test_a_printing_without_flavor_text_reads_null(world, stored):
    printing_id = world.one["printing_id"]
    mcp_world.execute(world.db, "UPDATE printings SET flavor_text = ? WHERE printing_id = ?",
                      (stored, printing_id))
    card = world.ok("get_card", printing_id=printing_id)
    assert card["flavor_text"] is None
    (row,) = [r for r in world.ok("search_cards", q="t:creature")["results"]
              if r["printing_id"] == printing_id]
    assert row["flavor_text"] is None


def test_the_tool_descriptions_name_flavor_text(world):
    tools = {t["name"]: t["description"] for t in world.rpc("tools/list")["result"]["tools"]}
    for name in ("search_cards", "get_card"):
        assert "flavor_text" in tools[name], name
