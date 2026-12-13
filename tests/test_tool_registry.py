import pytest

from mtg_collector.mcp_server import Registry, ToolSpec


def spec(description):
    return ToolSpec("twin", description, {"type": "object"}, lambda tenant, args: {})


def test_the_registry_refuses_two_tools_of_one_name():
    with pytest.raises(ValueError, match="'twin'"):
        Registry([spec("first"), spec("second")])
