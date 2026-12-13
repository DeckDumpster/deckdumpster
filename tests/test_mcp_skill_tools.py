"""The MCP tools the agent skills use (sp-7af91j), each against the endpoint it replaces."""

# The fixtures are imported from their modules, which ruff reads as redefinitions.
# ruff: noqa: F811

import pytest

from tests import mcp_world
from tests.mcp_world import provider, template, world  # noqa: F401 — fixtures

EXPECTED_TOOLS = {
    "find_commanders", "browse_commanders", "start_commander_deck", "get_commander_deck",
    "save_deck_plan", "add_commander_card", "add_basic_lands", "bling_deck", "analyze_mana",
    "find_cards_by_name", "find_jumpstart_cards", "find_printings_by_name",
    "insert_jumpstart_deck", "remove_planned_cards",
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
