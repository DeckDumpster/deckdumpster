"""Value and price history tools."""

from __future__ import annotations

from mtg_collector.db.set_value import set_value_cards
from mtg_collector.mcp_server import (
    _ID,
    _STRING,
    _STRING_LIST,
    Refusal,
    ToolSpec,
    _object,
    _Tenant,
)
from mtg_collector.services.value import (
    CONTAINERS,
    collection_value,
    container_value,
)


def _get_price_history(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import price_history

    with tenant.transaction() as conn:
        return price_history(conn, args["set"], args["collector_number"])


_VALUE_SCOPES = ["collection", *CONTAINERS]


def _check_get_value(args: dict) -> str | None:
    """An id names a container; the whole collection has none."""
    if (args["scope"] == "collection") != ("id" not in args):
        return "give an id with every scope but collection, and none with collection"
    return None


def _get_value(tenant: _Tenant, args: dict) -> dict:
    scope = args["scope"]
    with tenant.transaction() as conn:
        if scope == "collection":
            return {"scope": scope, **collection_value(conn)}
        container_id = int(args["id"])
        value = container_value(conn, scope, container_id)
        if value is None:
            raise Refusal(f"not found: {scope.replace('_', ' ')} {container_id}")
        return {"scope": scope, "id": container_id, **value}


def _get_value_history(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.routes.collection import collection_growth

    params = {"range": [str(int(args["range"]))]} if "range" in args else {}
    return collection_growth(tenant.database, params).obj


def _get_set_values(tenant: _Tenant, args: dict) -> dict:
    pricing = {key: args[key] for key in ("source", "price_type") if key in args}
    with tenant.transaction() as conn:
        return {"cards": set_value_cards(conn, args["sets"], **pricing)}


TOOLS = (
    ToolSpec(
        "get_price_history",
        "One printing's price history, named by set and collector_number: a list of date "
        "and price, oldest first, under one key per source and price type (for example "
        "tcgplayer_normal). Empty when no price was ever recorded.",
        _object({"set": _STRING, "collector_number": _STRING}, ("set", "collector_number")),
        _get_price_history),
    ToolSpec(
        "get_value",
        "The market value of the whole collection (scope collection), or of one deck, "
        "cube, binder, box or deck group (scope and its id), as its page shows it: total_value "
        "in USD from the preferred price source, in each copy's finish, and copy_count, "
        "the owned and ordered copies it covers (one with no price adds nothing). Never "
        "what was paid.",
        _object({"scope": {**_STRING, "enum": _VALUE_SCOPES}, "id": _ID}, ("scope",)),
        _get_value,
        check=_check_get_value),
    ToolSpec(
        "get_value_history",
        "The collection's recorded value day by day, owned and ordered copies: parallel "
        "dates, counts, tcg_values and ck_values, and earliest, the first acquisition "
        "date. range limits it to the last that many days; 0 or absent is all of it. "
        "The record is written nightly: written_at is when (null if never, and then "
        "there are no points), and behind is true when the collection, the prices or "
        "the day have moved since.",
        _object({"range": {"type": "integer", "minimum": 0, "maximum": 36500}}),
        _get_value_history),
    ToolSpec(
        "get_set_values",
        "Every printing of the named sets (set codes) with its price and how many copies "
        "of it there are (owned), as the Set value page reads them: by set, dearest first. "
        "source is tcgplayer (default) or cardkingdom; price_type is normal (default) or "
        "foil; price is null where there is none.",
        _object({"sets": _STRING_LIST,
                 "source": {**_STRING, "enum": ["tcgplayer", "cardkingdom"]},
                 "price_type": {**_STRING, "enum": ["normal", "foil"]}},
                ("sets",)),
        _get_set_values),
)
