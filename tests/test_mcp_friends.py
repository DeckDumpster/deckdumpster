"""The friends tools on /mcp do what the friends pages do."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

from tests.mcp_world import RESOURCE, provider, template, world  # noqa: F401 (fixtures)

EXPECTED_TOOLS = {
    "get_friends", "invite_link", "replace_invite_link", "open_invite", "ask_friend",
    "allow_friend", "ignore_friend_request", "set_friend_sees", "remove_friend",
    "search_friends_cards",
}


def test_the_tools_invite_ask_allow_switch_and_remove(world, monkeypatch):
    assert "turned off" in world.refused("get_friends")
    monkeypatch.setenv("MTGC_SHARING", "1")
    monkeypatch.setenv("MTGC_MCP_RESOURCE", RESOURCE)
    assert "Choose a name" in world.refused("invite_link")
    world.ok("set_name", name="Ryan")
    world.ok("set_name", who="bobby", name="Thaen")
    link = world.ok("invite_link")
    assert link["url"] == f"https://magic.test/invite/{link['token']}"
    assert world.ok("open_invite", who="bobby", token=link["token"])["state"] == "ask"
    assert world.ok("ask_friend", who="bobby", token=link["token"])["state"] == "asked"

    bobby = world.ids["bobby"]
    assert world.ok("get_friends")["requests"] == [
        {"id": bobby, "name": "Thaen", "email": "b@x.org", "you_see": False}]
    assert world.ok("allow_friend", id=bobby)["friends"][0]["sees_yours"]
    assert not world.ok("set_friend_sees", id=bobby, sees_yours=False)["friends"][0]["sees_yours"]
    world.ok("ask_friend", id=bobby)
    world.ok("ignore_friend_request", who="bobby", id=world.ids["alice"])
    assert world.ok("replace_invite_link")["token"] != link["token"]
    assert world.ok("remove_friend", id=bobby)["friends"] == []
    assert "not in your friends" in world.refused("remove_friend", id=bobby)
