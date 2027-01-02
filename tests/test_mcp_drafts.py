"""The saved draft tools on /mcp, and what set_deck_lines says of a draft's deck."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

from contextlib import closing

from mtg_collector.db.connection import open_connection
from mtg_collector.services.drafts import parse_table_draft, put_table_draft, save_draft
from mtg_collector.services.pull_list import pull_list
from tests.mcp_world import provider, template, world  # noqa: F401 (fixtures)

EXPECTED_TOOLS = {"list_drafts", "get_draft", "delete_draft", "get_pull_list", "tick_pull_list"}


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
    other_cube = world.ok("create_cube", name="Other")["cube"]["id"]

    read = world.ok("get_draft", id=draft_id)
    assert (read["name"], read["kind"], read["state"]) == (
        "Innistrad booster draft, 1 Jan 2027", "booster", "over")
    assert read["players"][0]["deck_name"] == "Ana's deck"
    assert read["packs"] == []
    assert read["half_decks"] == []

    # list_drafts filters by cube_id.
    assert [d["id"] for d in world.ok("list_drafts", cube_id=read["cube_id"])["drafts"]] == [draft_id]
    assert world.ok("list_drafts", cube_id=other_cube)["drafts"] == []

    assert world.ok("delete_draft", id=draft_id) == {"deleted": draft_id, "decks_deleted": 1}
    assert world.ok("list_drafts") == {"drafts": []}
    assert deck_id not in [d["id"] for d in world.ok("list_decks")["decks"]]
    for tool in ("get_draft", "delete_draft"):
        assert "not found" in world.refused(tool, id=draft_id)


def test_mcp_hides_sealed_pack_cards_while_under_way_and_shows_them_when_over(world):
    printing = world.one["printing_id"]
    card_name = world.one["name"]
    cube = world.ok("create_cube", name="Sealed Cube")["cube"]["id"]
    held = [c["copy_id"] for c in world.ok("get_card", printing_id=printing)["copies"]]
    world.ok("hold_cube_copies", id=cube, copy_ids=held[:1])

    def send(rev, state, pack_state, taken_by=None, pick=None):
        payload = parse_table_draft("sealed-1", {
            "v": 1, "rev": rev, "owner": "alice", "cube": cube, "kind": "booster",
            "made": "2027-01-02", "state": state,
            "players": [{"seat": 0, "name": "Alice", "bot": False},
                        {"seat": 1, "name": "Bo", "bot": False}],
            "packs": [{"number": 1, "round": 1, "seat": 0, "state": pack_state,
                       "cards": [{"printing": printing, "finish": "nonfoil",
                                  "taken_by": taken_by, "pick": pick}]}],
            "half_decks": [],
        })
        with closing(open_connection(world.db)) as conn:
            done = put_table_draft(conn, payload)
            conn.commit()
            return done["draft_id"]

    draft_id = send(1, "under_way", "sealed")
    listed = world.ok("list_drafts", cube_id=cube)
    got = world.ok("get_draft", id=draft_id)
    pull_refusal = world.refused("get_pull_list", id=draft_id)
    tick_refusal = world.refused("tick_pull_list", id=draft_id, line="x", ticked=True)
    for blob in (str(listed), str(got), pull_refusal, tick_refusal):
        assert printing not in blob
        assert card_name not in blob
    assert got["state"] == "under_way"
    assert got["packs"] == [{
        "id": got["packs"][0]["id"], "number": 1, "round": 1, "seat": 0,
        "state": "sealed", "card_count": 1, "cards": None}]
    assert "under way" in pull_refusal
    assert "under way" in tick_refusal

    send(2, "over", "drafted", taken_by=1, pick=1)
    finished = world.ok("get_draft", id=draft_id)
    assert finished["state"] == "over"
    assert finished["packs"][0]["state"] == "drafted"
    (card,) = finished["packs"][0]["cards"]
    assert (card["printing_id"], card["name"], card["taken_by"], card["pick"]) == (
        printing, card_name, 1, 1)

    # Deleting the draft removes its packs with it.
    assert world.ok("delete_draft", id=draft_id) == {"deleted": draft_id, "decks_deleted": 0}
    with closing(open_connection(world.db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM draft_packs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM draft_pack_cards").fetchone()[0] == 0


def test_set_deck_lines_refuses_a_drafts_deck_and_fills_an_ordinary_one(world):
    _, deck_id = _saved(world)
    lines = [{"printing_id": world.one["printing_id"], "qty": 1}]

    assert "from a draft" in world.refused("set_deck_lines", id=deck_id, lines=lines)
    assert world.ok("set_deck_lines", id=world.deck(), lines=lines)["lines"][0]["reserved"] == 1


def test_an_agent_ticks_a_pull_list_and_the_page_reads_the_same_ticks(world):
    draft_id, _ = _saved(world)
    held = [c["copy_id"] for c in world.ok("get_card", printing_id=world.one["printing_id"])["copies"]]
    cube = world.ok("get_draft", id=draft_id)["cube_id"]
    world.ok("hold_cube_copies", id=cube, copy_ids=held)
    assert world.ok("update_cube", id=cube, order="rarity")["cube"]["order"] == "rarity"

    (line,) = world.ok("get_pull_list", id=draft_id)["lines"]
    assert (line["need"], line["ticked"]) == (1, False)
    done = world.ok("tick_pull_list", id=draft_id, line=line["key"], ticked=True)
    assert (done["ticked"], done["total"], done["order"]) == (1, 1, "rarity")

    with closing(open_connection(world.db)) as conn:
        assert pull_list(conn, draft_id) == done  # what GET /api/drafts/<id>/pull answers
    assert "not on this list" in world.refused("tick_pull_list", id=draft_id, line="x", ticked=True)
    assert "not found" in world.refused("get_pull_list", id=draft_id + 1)
