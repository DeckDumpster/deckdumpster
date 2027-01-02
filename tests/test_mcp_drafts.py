"""The saved draft tools on /mcp, and what set_deck_lines says of a draft's deck."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

from contextlib import closing

from mtg_collector.db.connection import open_connection
from mtg_collector.services.drafts import save_draft
from tests.mcp_world import provider, template, world  # noqa: F401 (fixtures)

EXPECTED_TOOLS = {"list_drafts", "get_draft", "delete_draft"}


def _saved(world):
    """A draft of one of alice's cubes, saved; returns (draft id, deck id)."""
    printing = world.one["printing_id"]
    cube = world.ok("create_cube", name="Innistrad")["cube"]["id"]
    with closing(open_connection(world.db)) as conn:
        done = save_draft(conn, {
            "v": 1, "draft": "d1", "cube": cube, "kind": "booster", "made": "2027-01-01",
            "players": [{"seat": 0, "name": "Ana", "packs": [], "side": [], "basics": {},
                         "main": [[printing, "nonfoil", 1]]}]})
        conn.commit()
    (draft,) = world.ok("list_drafts")["drafts"]
    assert draft["id"] == done["draft_id"]
    return draft["id"], draft["players"][0]["deck_id"]


def test_an_agent_lists_reads_and_deletes_a_draft(world):
    draft_id, deck_id = _saved(world)

    read = world.ok("get_draft", id=draft_id)
    assert (read["name"], read["kind"]) == ("Innistrad booster draft, 1 Jan 2027", "booster")
    assert read["players"][0]["deck_name"] == "Ana's deck"

    assert world.ok("delete_draft", id=draft_id) == {"deleted": draft_id, "decks_deleted": 1}
    assert world.ok("list_drafts") == {"drafts": []}
    assert deck_id not in [d["id"] for d in world.ok("list_decks")["decks"]]
    for tool in ("get_draft", "delete_draft"):
        assert "not found" in world.refused(tool, id=draft_id)


def test_set_deck_lines_refuses_a_drafts_deck_and_fills_an_ordinary_one(world):
    _, deck_id = _saved(world)
    lines = [{"printing_id": world.one["printing_id"], "qty": 1}]

    assert "from a draft" in world.refused("set_deck_lines", id=deck_id, lines=lines)
    assert world.ok("set_deck_lines", id=world.deck(), lines=lines)["lines"][0]["reserved"] == 1
