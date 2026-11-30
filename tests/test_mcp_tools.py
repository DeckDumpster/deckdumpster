"""The v1 tool contract on /mcp (sp-oargj8), through auth, tenant binding and transport."""

import json

import pytest
from starlette.testclient import TestClient

from mtg_collector.search.keywords import load_keywords
from mtg_collector.tenancy import paths
from tests import mcp_world
from tests.fake_oidc import FakeProvider

TOOLS = {"search_cards", "get_card", "query_help", "collection_summary", "list_decks",
         "get_deck", "create_deck", "set_deck_lines", "release_deck", "delete_deck",
         "validate_deck"}
INVALID_PARAMS = -32602


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    home = tmp_path_factory.mktemp("mcp-home")
    return (home, *mcp_world.build_home(home))


@pytest.fixture(scope="module")
def provider():
    with FakeProvider() as p:
        yield p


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

    def snapshot(self):
        return [mcp_world.query(self.db, f"SELECT * FROM {t} ORDER BY id")
                for t in ("decks", "deck_expected_cards", "deck_cards", "movement_log")]


@pytest.fixture
def world(tmp_path, monkeypatch, template, provider):
    template_home, ids, held = template
    app = mcp_world.build_app(tmp_path, monkeypatch, provider, template_home)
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


def test_get_card_by_printing_id_and_by_set_and_number_agree(world):
    by_id = world.ok("get_card", printing_id=world.one["printing_id"])
    assert by_id["name"] == world.one["name"]
    by_number = world.ok("get_card", set=by_id["set_code"].upper(),
                         collector_number=by_id["collector_number"])
    assert by_number == by_id
    rest = world.client.get(f"/api/card/{world.one['printing_id']}",
                            headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert rest.json() == by_id


@pytest.mark.parametrize("arguments", [{"printing_id": "nope"},
                                       {"set": "zzz", "collector_number": "1"}])
def test_get_card_refuses_an_unknown_card(world, arguments):
    assert "card not found" in world.refused("get_card", **arguments)


# --- decks -----------------------------------------------------------------------

def test_collection_summary_counts_owned_reserved_and_free_copies(world):
    assert world.ok("collection_summary") == {
        "owned_copies": 4, "reserved_copies": 0, "available_copies": 4,
        "decks": 0, "deck_groups": 0}
    deck = world.deck()
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    mcp_world.execute(world.db, "INSERT INTO binders (id, name, created_at, updated_at) "
                                "VALUES (1, 'b', 'now', 'now')")
    mcp_world.execute(world.db, "UPDATE collection SET binder_id = 1 WHERE id = ?",
                      (world.other["copy_ids"][0],))
    assert world.ok("collection_summary") == {
        "owned_copies": 4, "reserved_copies": 1, "available_copies": 2,
        "decks": 1, "deck_groups": 0}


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
    ("set_deck_lines", {"lines": []}),
])
def test_an_unknown_deck_is_refused(world, name, extra):
    assert "deck not found" in world.refused(name, id=999, **extra)


@pytest.mark.parametrize("name,extra", [
    ("get_deck", {}), ("release_deck", {}), ("delete_deck", {}), ("validate_deck", {}),
    ("set_deck_lines", {"lines": []}),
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
    assert world.ok("get_deck", id=holder)["lines"][0]["reserved"] == 0
    world.ok("set_deck_lines", id=second, lines=[world.line(world.one)])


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


@pytest.mark.parametrize("label", ["Kitchen Table", None])
def test_validate_deck_says_when_it_cannot_check_a_format(world, label):
    deck = world.deck(**({"format": label} if label else {}))
    world.ok("set_deck_lines", id=deck, lines=[world.line(world.one)])
    result = world.ok("validate_deck", id=deck)
    assert result["checked"] is False and result["reason"]
    assert result["format"] == (label.lower() if label else None)
    assert "valid" not in result
