"""The MCP tools the agent skills use (sp-7af91j), each against the endpoint it replaces."""

# The fixtures are imported from their modules, which ruff reads as redefinitions.
# ruff: noqa: F811

import json

import pytest

from tests import mcp_world
from tests.mcp_world import provider, template, world  # noqa: F401 — fixtures

EXPECTED_TOOLS = {
    "find_commanders", "browse_commanders", "start_commander_deck", "get_commander_deck",
    "save_deck_plan", "add_commander_card", "add_basic_lands", "set_basic_lands", "bling_deck", "analyze_mana",
    "find_cards_by_name", "find_jumpstart_cards", "find_printings_by_name",
    "insert_jumpstart_deck", "remove_planned_cards", "set_card_category",
}

COMMANDER = "Greta, Sweettooth Scourge"  # black-green, in the fixture catalogue


def printing(world, name, finish="nonfoil"):
    return mcp_world.query(
        world.db,
        "SELECT p.printing_id, p.oracle_id FROM printings p JOIN cards c USING (oracle_id)"
        " JOIN sets s ON s.set_code = p.set_code WHERE c.name = ? AND s.digital = 0"
        " AND s.set_type NOT IN ('token', 'memorabilia') AND p.finishes LIKE ?"
        " ORDER BY p.printing_id LIMIT 1",
        (name, f'%"{finish}"%'))[0]


def own(world, name, qty=1):
    """Give alice ``qty`` copies of a card; returns (copy_ids, oracle_id)."""
    printing_id, oracle_id = printing(world, name)
    added = world.ok("add_copy", printing_id=printing_id, finish="nonfoil", qty=qty)
    return added["copy_ids"], oracle_id


@pytest.fixture
def commander(world):
    _, oracle_id = own(world, COMMANDER)
    return oracle_id


def make_deck(world, commander):
    return world.ok("start_commander_deck", commander_oracle_id=commander)["deck_id"]


def without(result, *keys):
    return {k: v for k, v in result.items() if k not in keys}


def test_find_commanders_answers_as_the_autocomplete_does(world, commander):
    found = world.ok("find_commanders", q="Greta")["commanders"]
    assert [c["name"] for c in found] == [COMMANDER]
    assert found == world.api("GET", "/api/deck-builder/commanders?q=Greta")
    assert world.ok("find_commanders", q="G")["commanders"] == []


def test_browse_commanders_answers_as_the_browse_endpoint_does(world, commander):
    found = world.ok("browse_commanders", colors="BG", cmc_max=5, sort="cmc")["commanders"]
    assert [c["name"] for c in found] == [COMMANDER]
    assert found == world.api(
        "GET", "/api/deck-builder/commanders/browse?colors=BG&cmc_max=5&sort=cmc")


def test_start_commander_deck_makes_the_deck_the_endpoint_makes(world, commander):
    made = world.ok("start_commander_deck", commander_oracle_id=commander)
    posted = world.api("POST", "/api/deck-builder", json={"commander_oracle_id": commander})
    assert without(made, "deck_id") == without(posted, "deck_id")
    assert made["name"] == COMMANDER
    assert "not found" in world.refused("start_commander_deck", commander_oracle_id="nope")


def test_save_deck_plan_saves_what_the_plan_endpoint_saves(world, commander):
    one, two = make_deck(world, commander), make_deck(world, commander)
    body = {"plan": "food", "sub_plans": [{"name": "Food", "target": 8}]}
    assert world.ok("save_deck_plan", id=one, **body) == {"ok": True}
    assert world.api("PUT", f"/api/deck-builder/{two}/plan", json=body) == {"ok": True}
    saved = [world.api("GET", f"/api/decks/{deck}") for deck in (one, two)]
    assert saved[0]["plan"] == "food"
    assert [saved[0][k] for k in ("plan", "sub_plans")] == \
           [saved[1][k] for k in ("plan", "sub_plans")]
    assert "deck not found" in world.refused("save_deck_plan", id=999, plan="x")


def test_add_commander_card_answers_as_the_add_endpoint_does(world, commander):
    one, two = make_deck(world, commander), make_deck(world, commander)
    (first, second), _ = own(world, "Forest", qty=2)
    added = world.ok("add_commander_card", id=one, collection_id=first, categories=["Lands"])
    posted = world.api("POST", f"/api/deck-builder/{two}/cards",
                       json={"collection_id": second, "categories": ["Lands"]})
    assert added["name"] == "Forest"
    assert without(added, "collection_id", "audit") == without(posted, "collection_id", "audit")
    assert without(added["audit"], "deck_id") == without(posted["audit"], "deck_id")


def test_an_unknown_category_adds_nothing(world, commander):
    deck = make_deck(world, commander)
    (copy,), _ = own(world, "Forest")
    before = world.snapshot()
    assert "Unknown category" in world.refused(
        "add_commander_card", id=deck, collection_id=copy, categories=["Lands", "Nonsense"])
    assert world.snapshot() == before


def test_add_basic_lands_answers_as_the_add_basics_endpoint_does(world, commander):
    one, two = make_deck(world, commander), make_deck(world, commander)
    own(world, "Forest", qty=4)
    added = world.ok("add_basic_lands", id=one, forest=2)
    posted = world.api("POST", f"/api/deck-builder/{two}/add-basics", json={"forest": 2})
    assert added == posted
    assert added["total_added"] == 2
    assert "at least one" in world.refused("add_basic_lands", id=one)


def test_set_basic_lands_sets_each_named_count_and_leaves_the_rest(world, commander):
    deck = make_deck(world, commander)
    world.ok("set_basic_lands", id=deck, forest=5, swamp=3)
    world.ok("set_basic_lands", id=deck, forest=2)
    planned = {line["name"]: line["quantity"]
               for line in world.api("GET", f"/api/decks/{deck}/expected")}
    assert (planned["Forest"], planned["Swamp"]) == (2, 3)
    assert "at least one" in world.refused("set_basic_lands", id=deck)


def test_add_basic_lands_refuses_a_deck_with_no_lands_category(world, commander):
    deck = world.deck("Plain", format="commander")
    own(world, "Forest", qty=2)
    before = world.snapshot()
    assert "no Lands category" in world.refused("add_basic_lands", id=deck, forest=2)
    assert world.snapshot() == before


def test_bling_deck_lists_the_swaps_the_endpoint_lists(world, commander):
    deck = make_deck(world, commander)
    (plain,), _ = own(world, "Forest")
    world.add_copies(deck, [plain])
    foil, _ = printing(world, "Forest", finish="foil")
    world.ok("add_copy", printing_id=foil, finish="foil")
    dry = world.ok("bling_deck", id=deck, dry_run=True)
    assert dry["swaps"] and not dry["applied"]
    assert dry == world.api("POST", f"/api/deck-builder/{deck}/bling", json={"dry_run": True})
    assert world.ok("bling_deck", id=deck)["applied"]


def test_analyze_mana_answers_as_the_mana_analysis_endpoint_does(world, commander):
    deck = make_deck(world, commander)
    printing_id, _ = printing(world, COMMANDER)
    world.plan(deck, {"printing_id": printing_id})
    analysis = world.ok("analyze_mana", id=deck)
    assert analysis["spell_count"] == 1
    assert analysis == world.api("GET", f"/api/deck-builder/{deck}/mana-analysis")


def test_get_commander_deck_narrows_as_the_sql_search_does(world, commander):
    deck = make_deck(world, commander)
    (held,), held_oracle = own(world, "Forest")
    world.add_copies(deck, [held])
    _, swamp = own(world, "Swamp")
    mcp_world.execute(
        world.db, "INSERT INTO edhrec_recommendations (commander_oracle_id, card_oracle_id,"
                  " inclusion_rate, synergy_score, fetched_at) VALUES (?, ?, 0.5, 0.1, ?)",
        (commander, swamp, "2026-01-01"))
    context = world.ok("get_commander_deck", id=deck)
    searched = world.api("POST", f"/api/deck-builder/{deck}/sql-search",
                         json={"where_clause": "c.name IN ('Swamp', 'Forest')"})
    assert context["color_identity"] == ["B", "G"]
    assert context["held_oracle_ids"] == [held_oracle]
    assert {c["oracle_id"]: c.get("edhrec_rate") for c in searched}[swamp] \
        == context["edhrec"][swamp]["inclusion_rate"] == 0.5


@pytest.mark.parametrize("name", ["Forest", "Thriving", COMMANDER])
def test_find_cards_by_name_answers_as_the_by_name_endpoint_does(world, name):
    found = world.ok("find_cards_by_name", name=name)["cards"]
    assert found
    assert found == world.api("GET", "/api/cards/by-name", params={"name": name})


def test_find_jumpstart_cards_answers_as_the_find_card_endpoint_does(world, commander):
    shape = {"color": "B", "type": "creature", "mv_max": 5, "theme": "food", "owned": True}
    found = world.ok("find_jumpstart_cards", **shape)["cards"]
    assert found == world.api("POST", "/api/jumpstart/find-card", json=shape)
    wide = {"rarity": "common", "limit": 5}
    assert world.ok("find_jumpstart_cards", **wide)["cards"] \
        == world.api("POST", "/api/jumpstart/find-card", json=wide)


def test_find_printings_by_name_answers_as_the_printings_endpoint_does(world):
    names = ["Forest", COMMANDER, "No Such Card"]
    found = world.ok("find_printings_by_name", names=names)["printings"]
    assert set(found) == {"Forest", COMMANDER}
    assert found == world.api("POST", "/api/jumpstart/printings-by-name", json={"names": names})


def jumpstart(theme):
    return {"color": "G", "theme": theme, "description": "d", "cards": [COMMANDER], "basics": 7}


def test_insert_jumpstart_deck_plans_what_the_insert_endpoint_plans(world):
    made = world.ok("insert_jumpstart_deck", **jumpstart("One"))
    posted = world.api("POST", "/api/jumpstart/insert-deck", json=jumpstart("Two"))
    assert made["name"] == "One (Jumpstart)"
    assert made["cards"] == posted["cards"]
    before = world.snapshot()
    assert "already exists" in world.refused("insert_jumpstart_deck", **jumpstart("One"))
    assert "No non-digital printing" in world.refused(
        "insert_jumpstart_deck", **{**jumpstart("Three"), "cards": ["No Such Card"]})
    assert world.snapshot() == before


def test_remove_planned_cards_removes_what_the_remove_endpoint_removes(world):
    one = world.ok("insert_jumpstart_deck", **jumpstart("One"))
    two = world.ok("insert_jumpstart_deck", **jumpstart("Two"))
    printing_id = one["cards"][0]["printing_id"]
    removed = world.ok("remove_planned_cards", id=one["deck_id"], printing_ids=[printing_id])
    posted = world.api("POST", f"/api/decks/{two['deck_id']}/expected-cards/remove",
                       json={"printing_id": printing_id})
    assert removed["removed"] == posted["removed"] == 1
    planned = [world.api("GET", f"/api/decks/{d['deck_id']}/expected") for d in (one, two)]
    assert [(c["printing_id"], c["quantity"]) for c in planned[0]] \
        == [(c["printing_id"], c["quantity"]) for c in planned[1]]


WU_COMMANDER = "Geist of Saint Traft"  # white-blue, stored ["U", "W"]


def add_card_row(world, name, colors, type_line="Creature", oracle_text="", rate=None,
                 commander=None, qty=1):
    """A catalogue card of the test's own, owned ``qty`` times; returns (copy_ids, oracle_id)."""
    oracle_id, printing_id = f"oracle-{name}", f"printing-{name}"
    mcp_world.execute(
        world.db, "INSERT INTO cards (oracle_id, name, type_line, oracle_text, colors,"
                  " color_identity, cmc) VALUES (?, ?, ?, ?, ?, ?, 2)",
        (oracle_id, name, type_line, oracle_text, json.dumps(colors), json.dumps(colors)))
    mcp_world.execute(
        world.db, "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number,"
                  " finishes, image_uri, card_name) VALUES (?, ?,"
                  " (SELECT set_code FROM sets WHERE digital = 0 LIMIT 1), ?,"
                  " '[\"nonfoil\"]', ?, ?)",
        (printing_id, oracle_id, name, f"https://img.test/{name}", name))
    added = world.ok("add_copy", printing_id=printing_id, finish="nonfoil", qty=qty)
    if rate is not None:
        mcp_world.execute(
            world.db, "INSERT INTO edhrec_recommendations (commander_oracle_id, card_oracle_id,"
                      " inclusion_rate, fetched_at) VALUES (?, ?, ?, '2026-01-01')",
            (commander, oracle_id, rate))
    return added["copy_ids"], oracle_id


def add_commander(world, name, colors):
    return add_card_row(world, name, colors, type_line="Legendary Creature — Test")[1]


def read_both(world, deck):
    """The deck's read through the tool and the route, which must agree."""
    tool = world.ok("get_commander_deck", id=deck)
    route = world.api("GET", f"/api/deck-builder/{deck}")
    assert [tool[k] for k in ("categories", "cards")] == [route[k] for k in ("categories", "cards")]
    return tool


def category(read, name):
    return next(c for c in read["categories"] if c["name"] == name)


def counts(read):
    return {c["name"]: c["count"] for c in read["categories"] if c["count"]}


def refusal(world, deck, **arguments):
    """The refusal the tool and the route give for one add; the deck is unchanged."""
    before = world.snapshot()
    result = world.call("add_commander_card", id=deck, **arguments)
    assert result.get("isError") is True, result
    posted = world.client.request(
        "POST", f"/api/deck-builder/{deck}/cards", json=arguments,
        headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert posted.status_code == 409, posted.text
    assert result["structuredContent"] == posted.json()
    assert result["content"][0]["text"] == posted.json()["error"]
    assert world.snapshot() == before
    return posted.json()["refusal"]


def fill_to(world, deck, total):
    """Plan basics until the deck counts ``total`` cards, the commander included."""
    forest, _ = printing(world, "Forest")
    world.plan(deck, {"printing_id": forest}, qty=total - 1)


def test_browse_commanders_matches_the_colours_in_any_order(world):
    add_commander(world, "White Blue", ["U", "W"])
    add_commander(world, "Mono White", ["W"])
    add_commander(world, "Mono Blue", ["U"])
    add_commander(world, "No Colour", [])
    for colors in ("WU", "UW"):
        found = world.ok("browse_commanders", colors=colors)["commanders"]
        assert [c["name"] for c in found] == ["White Blue"]
        assert found == world.api(
            "GET", f"/api/deck-builder/commanders/browse?colors={colors}")
    assert [c["name"] for c in world.ok("browse_commanders", colors="C")["commanders"]] \
        == ["No Colour"]


def test_browse_commanders_shows_an_owned_printing_and_its_image(world, commander):
    (found,) = world.ok("browse_commanders", name="Greta")["commanders"]
    owned, _ = printing(world, COMMANDER)
    ((image, set_code, number),) = mcp_world.query(
        world.db, "SELECT image_uri, set_code, collector_number FROM printings"
                  " WHERE printing_id = ?", (owned,))
    assert [found[k] for k in ("printing_id", "image_uri", "set_code", "collector_number")] \
        == [owned, image, set_code, number]


def test_a_planned_card_with_no_copy_has_a_category_and_is_counted(world, commander):
    deck = make_deck(world, commander)
    forest, forest_oracle = printing(world, "Forest")
    world.plan(deck, {"printing_id": forest}, qty=3)
    read = read_both(world, deck)
    assert [(c["oracle_id"], c["category"], c["quantity"]) for c in read["cards"]] \
        == [(forest_oracle, "Lands", 3)]
    assert counts(read) == {"Lands": 3}
    assert [category(read, "Lands")[k] for k in ("target", "gap")] == [38, 35]


def test_a_changed_category_stays_with_the_card_and_can_be_cleared(world, commander):
    deck = make_deck(world, commander)
    (copy,), oracle = add_card_row(world, "Bear", ["G"])
    other, _ = "printing-Bear-2", None
    mcp_world.execute(
        world.db, "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number,"
                  " finishes, card_name) SELECT ?, oracle_id, set_code, 'Bear2', finishes,"
                  " card_name FROM printings WHERE printing_id = 'printing-Bear'", (other,))
    world.plan(deck, {"printing_id": "printing-Bear"})
    assert counts(read_both(world, deck)) == {"Plan Cards": 1}

    changed = world.ok("set_card_category", id=deck, oracle_id=oracle, category="Ramp")
    assert changed == world.api("PUT", f"/api/deck-builder/{deck}/category",
                                json={"oracle_id": oracle, "category": "Ramp"})
    assert counts(read_both(world, deck)) == {"Ramp": 1}

    world.ok("add_commander_card", id=deck, collection_id=copy)
    assert counts(read_both(world, deck)) == {"Ramp": 1}
    world.api("POST", f"/api/decks/{deck}/expected-cards/swap",
              json={"old_printing_id": "printing-Bear", "new_printing_id": other})
    assert counts(read_both(world, deck)) == {"Ramp": 1}
    world.api("DELETE", f"/api/deck-builder/{deck}/cards", json={"collection_id": copy})
    assert counts(read_both(world, deck)) == {"Ramp": 1}

    world.ok("set_card_category", id=deck, oracle_id=oracle)
    assert counts(read_both(world, deck)) == {"Plan Cards": 1}
    before = world.snapshot()
    assert "Unknown category" in world.refused(
        "set_card_category", id=deck, oracle_id=oracle, category="Food")
    assert world.snapshot() == before


def test_a_card_filed_twice_counts_once_in_template_order(world, commander):
    deck = make_deck(world, commander)
    (copy,), _ = add_card_row(world, "Bear", ["G"])
    world.ok("add_commander_card", id=deck, collection_id=copy,
             categories=["Plan Cards", "Ramp"])
    assert counts(read_both(world, deck)) == {"Ramp": 1}


def test_suggestions_are_free_copies_in_the_colours_best_first(world, commander):
    deck = make_deck(world, commander)
    add_card_row(world, "Zed", ["G"], rate=0.9, commander=commander)
    add_card_row(world, "Aab", ["G"])
    (free,), _ = add_card_row(world, "Abb", ["B"], qty=1)
    (decked,), _ = add_card_row(world, "Decked", ["G"])
    (bound,), _ = add_card_row(world, "Bindered", ["G"])
    (boxed,), _ = add_card_row(world, "Boxed", ["G"])
    (cubed,), cubed_oracle = add_card_row(world, "Cubed", ["G"])
    add_card_row(world, "Blue", ["U"])
    add_card_row(world, "Planned", ["G"])
    world.add_copies(world.deck("Other"), [decked])
    binder = world.api("POST", "/api/binders", json={"name": "b"})["id"]
    world.api("POST", f"/api/binders/{binder}/cards", json={"collection_ids": [bound]})
    box = world.api("POST", "/api/boxes", json={"name": "x"})["id"]
    world.api("POST", f"/api/boxes/{box}/cards", json={"collection_ids": [boxed]})
    cube = world.ok("create_cube", name="c")["cube"]["id"]
    world.ok("set_cube_line", id=cube, oracle_id=cubed_oracle, qty=1)
    world.ok("hold_cube_copies", id=cube, copy_ids=[cubed])
    world.plan(deck, {"printing_id": "printing-Planned"})

    read = read_both(world, deck)
    names = [s["name"] for s in category(read, "Plan Cards")["suggestions"]]
    mine = [n for n in names if not n.startswith(world.one["name"][:4])]
    assert mine[0] == "Zed"
    assert [n for n in names if n in ("Aab", "Abb")] == ["Aab", "Abb"]
    assert not {"Decked", "Bindered", "Boxed", "Cubed", "Blue", "Planned", COMMANDER} & set(names)
    assert next(s for s in category(read, "Plan Cards")["suggestions"]
                if s["name"] == "Abb")["collection_id"] == free


def test_a_free_copy_past_two_hundred_others_is_still_suggested(world, commander):
    deck = make_deck(world, commander)
    add_card_row(world, "Aardvark", ["G"], qty=250)
    add_card_row(world, "Zebra", ["G"])
    names = [s["name"] for s in category(read_both(world, deck), "Plan Cards")["suggestions"]]
    assert "Zebra" in names


def test_a_card_outside_the_colours_is_refused_as_data(world, commander):
    deck = make_deck(world, commander)
    (blue,), _ = add_card_row(world, "Blue", ["G", "U"])
    assert refusal(world, deck, collection_id=blue) == {
        "kind": "outside_colors", "card": "Blue", "colors_outside": ["U"],
        "commander": COMMANDER, "commander_colors": ["B", "G"]}


def test_a_colourless_commander_refuses_any_colour(world):
    deck = make_deck(world, add_commander(world, "No Colour", []))
    (blue,), _ = add_card_row(world, "Blue", ["U"])
    assert refusal(world, deck, collection_id=blue)["kind"] == "outside_colors"


def test_a_second_copy_is_refused_as_data(world, commander):
    deck = make_deck(world, commander)
    (first, second), _ = add_card_row(world, "Bear", ["G"], qty=2)
    world.ok("add_commander_card", id=deck, collection_id=first, categories=["Ramp"])
    assert refusal(world, deck, collection_id=second) == {"kind": "second_copy", "card": "Bear"}
    assert refusal(world, deck, printing_id="printing-Bear") \
        == {"kind": "second_copy", "card": "Bear"}


def test_the_hundred_and_first_card_is_refused_as_data(world, commander):
    deck = make_deck(world, commander)
    fill_to(world, deck, 100)
    (bear,), _ = add_card_row(world, "Bear", ["G"])
    assert refusal(world, deck, collection_id=bear) == {"kind": "deck_full", "count": 100}
    assert refusal(world, deck, printing_id="printing-Bear")["kind"] == "deck_full"


def test_a_copy_for_a_planned_line_fits_a_full_deck(world, commander):
    deck = make_deck(world, commander)
    fill_to(world, deck, 99)
    (bear,), _ = add_card_row(world, "Bear", ["G"])
    world.plan(deck, {"printing_id": "printing-Bear"})
    world.ok("add_commander_card", id=deck, collection_id=bear, categories=["Ramp"])


def test_add_basic_lands_stops_at_a_hundred(world, commander):
    deck = make_deck(world, commander)
    swamp, _ = printing(world, "Swamp")
    world.plan(deck, {"printing_id": swamp}, qty=97)
    own(world, "Forest", qty=5)
    added = world.ok("add_basic_lands", id=deck, forest=5)
    assert (added["total_added"], added["basics"]["Forest"]["added"]) == (2, 2)


def test_a_card_goes_on_the_plan_without_a_copy(world, commander):
    deck = make_deck(world, commander)
    add_card_row(world, "Bear", ["G"])
    added = world.ok("add_commander_card", id=deck, printing_id="printing-Bear",
                     categories=["Ramp"])
    assert added["name"] == "Bear"
    read = read_both(world, deck)
    assert counts(read) == {"Ramp": 1}
    assert world.ok("get_commander_deck", id=deck)["held_oracle_ids"] == []


def test_a_free_copy_is_accepted_after_another_printing_is_chosen(world, commander):
    deck = make_deck(world, commander)
    (copy,), _ = add_card_row(world, "Bear", ["G"])
    mcp_world.execute(
        world.db, "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number,"
                  " finishes, card_name) SELECT 'printing-Bear-2', oracle_id, set_code, 'Bear2',"
                  " finishes, card_name FROM printings WHERE printing_id = 'printing-Bear'")
    world.plan(deck, {"printing_id": "printing-Bear"})
    world.api("POST", f"/api/decks/{deck}/expected-cards/swap",
              json={"old_printing_id": "printing-Bear", "new_printing_id": "printing-Bear-2"})
    assert world.ok("add_commander_card", id=deck, collection_id=copy,
                    categories=["Ramp"])["deck_card_count"] == 1


@pytest.mark.parametrize("state", ["ready", "constructed"])
def test_a_deck_starts_with_the_name_printing_and_state_chosen(world, commander, state):
    chosen, _ = printing(world, COMMANDER, finish="foil")
    body = {"commander_oracle_id": commander, "name": "Sweets",
            "commander_printing_id": chosen, "state": state}
    made = world.ok("start_commander_deck", **body)
    posted = world.api("POST", "/api/deck-builder", json=body)
    assert without(made, "deck_id") == without(posted, "deck_id")
    for deck_id in (made["deck_id"], posted["deck_id"]):
        deck = world.api("GET", f"/api/decks/{deck_id}")
        assert [deck[k] for k in ("name", "commander_printing_id", "state")] \
            == ["Sweets", chosen, state]


def test_a_deck_started_from_the_collection_takes_free_copies_to_the_targets(world, commander):
    ramp = [add_card_row(world, f"Rock{i:02}", [], type_line="Artifact",
                         oracle_text="{T}: Add {C}.")[0][0] for i in range(12)]
    add_card_row(world, "Blue", ["U"])
    (taken,), _ = add_card_row(world, "Taken", ["G"])
    world.add_copies(world.deck("Other"), [taken])
    own(world, "Forest", qty=40)
    body = {"commander_oracle_id": commander, "start": "collection"}
    deck = world.ok("start_commander_deck", **body)["deck_id"]
    read = read_both(world, deck)
    assert category(read, "Ramp")["count"] == 10
    assert category(read, "Mass Disruption")["gap"] > 0
    assert category(read, "Lands")["count"] == 38
    assert sum(c["quantity"] for c in read["cards"]) + 1 <= 100
    held = {r[0] for r in mcp_world.query(
        world.db, "SELECT collection_id FROM deck_cards WHERE deck_id = ?", (deck,))}
    assert len(held & set(ramp)) == 10 and taken not in held
    assert not {"Blue", "Taken"} & {c["name"] for c in read["cards"]}


def test_a_fill_stops_at_its_limits_and_splits_basics_by_pips(world, commander):
    """61 cards besides commander and lands, 12 nonbasic lands, basics by pips."""
    def offer(prefix, count, type_line="Creature", text="", cost="{B}{B}{G}"):
        for i in range(count):
            name = f"{prefix}{i:02}"
            add_card_row(world, name, ["B", "G"], type_line=type_line, oracle_text=text,
                         rate=0.9, commander=commander)
            mcp_world.execute(world.db, "UPDATE cards SET mana_cost = ? WHERE name = ?",
                              (cost, name))

    offer("Ramp", 11, text="{T}: Add {G}.")
    offer("Draw", 13, text="Draw a card.")
    offer("Kill", 13, text="Destroy target creature.")
    offer("Wipe", 7, text="Destroy all creatures.")
    offer("Plan", 31)
    offer("Land", 15, type_line="Land", cost="")
    own(world, "Swamp", qty=40)
    own(world, "Forest", qty=40)

    deck = world.ok("start_commander_deck", commander_oracle_id=commander,
                    start="collection")["deck_id"]
    read = read_both(world, deck)
    assert counts(read) == {"Ramp": 10, "Card Advantage": 12, "Targeted Disruption": 12,
                            "Mass Disruption": 6, "Plan Cards": 21, "Lands": 38}
    lands = {c["name"]: c["quantity"] for c in read["cards"] if c["category"] == "Lands"}
    assert sum(q for name, q in lands.items() if name.startswith("Land")) == 12
    # Two black pips to one green, over the 26 lands left.
    assert (lands["Swamp"], lands["Forest"]) == (17, 9)


def test_a_category_filed_on_add_outlives_the_copy(world, commander):
    deck = make_deck(world, commander)
    (copy,), oracle = add_card_row(world, "Bear", ["G"])
    world.ok("add_commander_card", id=deck, collection_id=copy, categories=["Ramp"])
    world.api("DELETE", f"/api/deck-builder/{deck}/cards", json={"collection_id": copy})
    mcp_world.execute(world.db, "DELETE FROM collection WHERE id = ?", (copy,))
    assert [(c["oracle_id"], c["category"]) for c in read_both(world, deck)["cards"]] \
        == [(oracle, "Ramp")]


def test_only_a_commander_deck_plans_a_card_without_a_copy(world, commander):
    add_card_row(world, "Bear", ["G"])
    deck = world.deck("Modern")
    before = world.snapshot()
    assert "commander deck" in world.refused(
        "add_commander_card", id=deck, printing_id="printing-Bear")
    assert world.snapshot() == before
