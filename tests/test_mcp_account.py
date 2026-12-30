"""The account tools on /mcp: the name friends see."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

from tests.mcp_world import provider, template, world  # noqa: F401 (fixtures)

EXPECTED_TOOLS = {"get_name", "set_name"}


def test_a_name_is_chosen_changed_and_cleared_and_the_web_reads_the_same(world):
    assert world.ok("get_name") == {"accounts": True, "name": None}
    assert world.ok("set_name", name="Ryan")["name"] == "Ryan"
    assert world.api("GET", "/api/name") == world.ok("get_name")
    assert "taken" in world.refused("set_name", who="bobby", name="RYAN")
    assert "2 to 20" in world.refused("set_name", name="a b")
    assert world.ok("set_name", name="")["name"] is None
