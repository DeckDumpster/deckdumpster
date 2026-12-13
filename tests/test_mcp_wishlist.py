"""The wishlist tools on /mcp."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import pytest

from tests.mcp_world import provider, template, world  # noqa: F401 (fixtures)

EXPECTED_TOOLS = {
    "list_wishlist", "get_wishlist_entry", "add_wishlist", "update_wishlist_entry",
    "fulfill_wishlist_entry", "delete_wishlist_entry",
}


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
