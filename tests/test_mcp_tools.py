"""The v1 tool contract on /mcp (sp-oargj8), through auth, tenant binding and transport."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import importlib
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from mtg_collector.tenancy import paths
from tests.mcp_world import INVALID_PARAMS, provider, template, world  # noqa: F401 (fixtures)


def expected_tools() -> set[str]:
    """The names every tool group's test file expects to be served."""
    return {
        name
        for path in Path(__file__).parent.glob("test_mcp_*.py")
        for name in getattr(importlib.import_module(f"tests.{path.stem}"), "EXPECTED_TOOLS", ())
    }


def test_initialize_and_tools_list_name_every_tool_with_an_object_schema(world):
    init = world.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "t", "version": "0"}})["result"]
    assert init["capabilities"]["tools"] is not None
    assert init["protocolVersion"]
    tools = world.rpc("tools/list")["result"]["tools"]
    assert {t["name"] for t in tools} == expected_tools()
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


def test_every_resource_a_tool_creates_can_be_read_listed_updated_and_deleted():
    tools = expected_tools()
    resources = [name.removeprefix("create_") for name in tools if name.startswith("create_")]
    assert {f"{verb}_{r}" for r in resources for verb in ("get", "update", "delete")} <= tools
    assert {f"list_{r}{'es' if r.endswith('x') else 's'}" for r in resources} <= tools
