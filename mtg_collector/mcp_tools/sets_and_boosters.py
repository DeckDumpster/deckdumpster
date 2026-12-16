"""Set and booster tools."""

from __future__ import annotations

from mtg_collector.db import (
    set_browse,
    set_index,
)
from mtg_collector.mcp_server import (
    _SQLITE_INT_MAX,
    _STRING,
    Refusal,
    ToolSpec,
    _object,
    _Tenant,
)
from mtg_collector.services.pack_generator import PackGenerator, UnknownSheet


def _generator(tenant: _Tenant) -> PackGenerator:
    from mtg_collector.cli.crack_pack_server import NO_BOOSTER_DATA

    if tenant.generator is None:
        raise Refusal(NO_BOOSTER_DATA)
    return tenant.generator


def _list_sets(tenant: _Tenant, args: dict) -> dict:
    generator = _generator(tenant)
    products = generator.products_by_set()
    booster_sets = [{"code": code, "name": name, "products": products[code]}
                    for code, name in generator.list_sets()]
    with tenant.transaction() as conn:
        return {"sets": set_index.set_index(conn), "booster_sets": booster_sets}


def _get_set_cards(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import (
        PageParamError,
        SetNotCached,
        parse_set_browse_request,
        set_browse_page,
    )

    # The query string the page would send, so one parser judges both.
    # A JSON Schema integer may arrive as 1.0, which that parser would refuse as "1.0".
    params = {key: [",".join(value) if key == "sections"
                    else str(int(value) if key in ("limit", "offset") else value)]
              for key, value in args.items() if key != "set_code"}
    try:
        request = parse_set_browse_request(args["set_code"], params)
        with tenant.transaction() as conn:
            return set_browse_page(conn, *request)
    except (PageParamError, SetNotCached) as e:
        raise Refusal(str(e)) from None


def _booster_source(tenant: _Tenant, set_code: str, product: str) -> PackGenerator:
    """The generator, once it is known to have this set and product."""
    generator = _generator(tenant)
    try:
        products = generator.list_products(set_code)
    except ValueError as e:
        raise Refusal(f"{e}; list_sets names the sets that have it under booster_sets") from None
    if product.lower() not in products:
        raise Refusal(
            f"set '{set_code.lower()}' has no booster product '{product}'; "
            f"it has: {', '.join(sorted(products))}")
    return generator


def _generate_booster(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import booster_pack

    set_code, product = args["set_code"], args["product"]
    with tenant.transaction() as conn:
        generator = _booster_source(tenant, set_code, product)
        seed = args.get("seed")
        return booster_pack(generator, conn, set_code, product,
                            seed=None if seed is None else int(seed))


def _get_booster_sheets(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import booster_sheets

    set_code, product = args["set_code"], args["product"]
    with tenant.transaction() as conn:
        generator = _booster_source(tenant, set_code, product)
        try:
            return booster_sheets(generator, conn, set_code, product,
                                  sheet=args.get("sheet"), cards=args.get("cards", True))
        except UnknownSheet as e:
            raise Refusal(str(e)) from None


_BOOSTER_PROPERTIES = {"set_code": _STRING, "product": _STRING}
_BOOSTER_HELP = (
    "list_sets' booster_sets names the sets and each one's products (such as play or "
    "collector)."
)


TOOLS = (
    ToolSpec(
        "list_sets",
        "Every set whose cards are known, newest release first, as the Sets page shows "
        "them: set_code, set_name, set_type, released_at, digital, base_set_size, "
        "total_set_size, and the caller's completion as printings owned of printings in "
        "the set: owned_all of total_all, and owned_base of total_base for the base set "
        "(null when the set's base size is unknown). booster_sets lists the sets a booster "
        "can be opened from (code, name, products), for generate_booster and "
        "get_booster_sheets.",
        _object(), _list_sets),
    ToolSpec(
        "get_set_cards",
        "One set's printings as the set's binder page shows them, one row per printing, "
        "each with owned (the caller's owned copies per finish), qty (their sum), section "
        "and prices; total counts the rows the view matches. filter have or need keeps "
        "printings owned or not owned, q matches the card name, and sections defaults to "
        "all. limit defaults to 250; page with offset. At offset 0 the set and the "
        "completion counts of list_sets come too.",
        _object(
            {"set_code": _STRING, "q": _STRING,
             "filter": {**_STRING, "enum": list(set_browse.FILTERS)},
             "sort": {**_STRING, "enum": list(set_browse.SORT_KEYS)},
             "order": {**_STRING, "enum": ["asc", "desc"]},
             "sections": {"type": "array", "minItems": 1,
                          "items": {**_STRING, "enum": list(set_browse.SECTIONS)}},
             "limit": {"type": "integer"},
             "offset": {"type": "integer", "minimum": 0, "maximum": _SQLITE_INT_MAX}},
            ("set_code",)),
        _get_set_cards),
    ToolSpec(
        "generate_booster",
        "Open a virtual booster pack; nothing is added to the collection (add_copy does "
        f"that). {_BOOSTER_HELP} Returns the pack's cards with prices, owned (the "
        "caller's owned copies of that printing per finish) and owned_qty (their sum), and "
        "the seed, which opens the same pack again when passed back.",
        _object({**_BOOSTER_PROPERTIES,
                 "seed": {"type": "integer", "minimum": 0, "maximum": _SQLITE_INT_MAX}},
                ("set_code", "product")),
        _generate_booster),
    ToolSpec(
        "get_booster_sheets",
        "How a booster product is built: variants (each with its probability and how many "
        "cards it draws from each sheet) and sheets (each card with its weight, pull_rate, "
        "prices and the caller's owned copies). sheet, a sheet name as the variants' contents "
        "list them, returns that sheet alone, with all the variants. cards false returns "
        "each sheet's foil, total_weight and card_count without its cards. "
        f"{_BOOSTER_HELP}",
        _object({**_BOOSTER_PROPERTIES, "sheet": _STRING,
                 "cards": {"type": "boolean", "default": True}},
                ("set_code", "product")),
        _get_booster_sheets),
)
