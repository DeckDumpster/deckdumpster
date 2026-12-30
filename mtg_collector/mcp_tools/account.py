"""The caller's own account: the name friends see."""

from __future__ import annotations

from mtg_collector.db.registry import NAME_RULE, NameNotAllowed, NameTaken
from mtg_collector.mcp_server import _STRING, Refusal, ToolSpec, _object, _Tenant
from mtg_collector.services.account_name import read_name, write_name


def _get_name(tenant: _Tenant, args: dict) -> dict:
    return read_name(tenant.tenant_id)


def _set_name(tenant: _Tenant, args: dict) -> dict:
    if tenant.tenant_id is None:
        raise Refusal("this site has no accounts")
    try:
        return write_name(tenant.tenant_id, args["name"])
    except (NameNotAllowed, NameTaken) as e:
        raise Refusal(str(e)) from None


TOOLS = [
    ToolSpec(
        "get_name",
        "The name you chose for friends to see, null if none. accounts is false on a site "
        "without accounts, which has no names.",
        _object(),
        _get_name,
    ),
    ToolSpec(
        "set_name",
        f"Choose or change the name friends see: {NAME_RULE}, unique ignoring capitals. "
        'Pass "" to clear it.',
        _object({"name": _STRING}, ("name",)),
        _set_name,
    ),
]
