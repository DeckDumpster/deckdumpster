"""``/mcp``: dumpster-kit's v1 tool contract over Streamable HTTP.

``McpEndpoint`` is the ASGI app the route table mounts. Who is calling is settled
before a request gets here (``mcp_auth`` admits the bearer, the tenant middleware
binds the tenant), so a tool only ever opens the caller's own database. No SQL
lives here: each tool calls a function an ``/api`` route also calls, or a
repository method.

The SDK's low-level server is used because the contract wants an unknown tool
answered as a JSON-RPC error; its high-level server answers with a tool result.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import os
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import anyio
from jsonschema import Draft202012Validator
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import (
    StreamableHTTPASGIApp,
    StreamableHTTPSessionManager,
)
from mcp.shared.exceptions import MCPError
from mcp_types import (
    INVALID_PARAMS,
    CallToolResult,
    ListToolsResult,
    TextContent,
)
from mcp_types import Tool as McpTool
from starlette.responses import Response

from mtg_collector.db import set_browse, set_index
from mtg_collector.db.card_rules import card_rules
from mtg_collector.db.models import (
    CUBE_PACK_MODES,
    DECK_STATE_CONSTRUCTED,
    Binder,
    BinderNotFound,
    BinderRepository,
    Box,
    BoxNotFound,
    BoxRepository,
    CollectionEntry,
    CollectionRepository,
    CubeRepository,
    DeckGroupRepository,
    DeckRepository,
    Order,
    OrderRepository,
    PrintingRepository,
    SealedCollectionRepository,
    move_copies,
)
from mtg_collector.db.set_value import set_value_cards
from mtg_collector.mcp_digest import DIGEST_CARD_FIELDS, lines_digest
from mtg_collector.mcp_imports import (
    CSV_FORMATS,
    ORDER_FORMATS,
    IngestError,
    assign_batch_to_deck,
    delete_batch,
    get_batch,
    import_ids,
    import_list,
    import_order,
    list_batches,
    update_batch,
)
from mtg_collector.search.keywords import STATUS_ORDER, load_keywords
from mtg_collector.services import sealed
from mtg_collector.services.pack_generator import PackGenerator
from mtg_collector.services.value import CONTAINERS, collection_value, container_value
from mtg_collector.tenancy.connection import tenant_connection, tenant_db_path
from mtg_collector.utils import CONDITIONS

SERVER_NAME = "deckdumpster"
#: The SDK stops a request at 4 MiB, which refuses ordinary phone photos. The
#: Upload page has no limit of its own; Cloudflare, in front of the site, stops a
#: request at 100 MB, so this is the same bound.
MAX_REQUEST_BYTES = 100 * 1024 * 1024
ZONES = ["mainboard", "sideboard", "commander"]
MAX_CARD_BATCH = 500
#: The tool's ``decks`` values, and the repository's name for each.
_GROUP_DELETE_MODES = {"ungroup": "ungroup", "delete": "delete_decks"}
_SQLITE_INT_MAX = 2**63 - 1
_ORDER_COPY_FIELDS = (
    "printing_id", "name", "set_code", "set_name", "collector_number", "rarity",
    "image_uri", "finish", "condition", "status", "purchase_price", "acquired_at",
)
_SEARCH_EXAMPLES = (
    "t:creature c:g mv<=3 (green creatures with mana value 3 or less)",
    'o:"draw a card" r>=rare (rare or better cards that draw a card)',
)


_STATUS_RULE = "; ".join(
    f"{source} to {', '.join(targets)}"
    for source, targets in CollectionRepository.VALID_TRANSITIONS.items())


_RULES_FIELDS = (
    "oracle_text, power and toughness (absent when the card has none), keywords, and "
    "min_rarity (the lowest rarity of any printing of the card, common < uncommon < rare "
    "< mythic; special or bonus only when it has no other)"
)


class Refusal(Exception):
    """The call was well formed and the answer is no: an ``isError`` result."""


class _Tenant:
    """The calling tenant's database. Everything here blocks."""

    def __init__(self, db_path: str, generator: PackGenerator | None = None):
        self.db_path = db_path
        #: The server's booster data: catalogue only, the same for every tenant.
        self.generator = generator

    @property
    def tenant_id(self) -> str | None:
        """What images and recognition keys are filed under; None single-tenant."""
        from mtg_collector.access import multitenant_enabled
        from mtg_collector.tenancy.context import current_tenant

        return current_tenant().value if multitenant_enabled() else None

    def database(self):
        from mtg_collector.cli import crack_pack_server as cps

        # Opening a missing file would create an empty database in its place.
        if not os.path.exists(tenant_db_path(self.db_path)):
            raise Refusal("no collection data for this account")
        return tenant_connection(self.db_path, cps._shared_db_path)

    @contextlib.contextmanager
    def transaction(self):
        """Commit when the block returns, roll back when it raises."""
        conn = self.database()
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    handler: Callable[[_Tenant, dict], dict]
    #: Runs before the schema check, for a refusal the contract words itself:
    #: raises Refusal, or returns the arguments the schema then judges.
    prepare: Callable[[dict], dict] = lambda arguments: arguments


def _object(properties: dict | None = None, required: tuple = ()) -> dict:
    schema = {"type": "object", "properties": properties or {}, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return schema


_STRING = {"type": "string"}
_ID = {"type": "integer", "minimum": 1, "maximum": _SQLITE_INT_MAX}
_DECK_ID = _object({"id": _ID}, ("id",))
_CARD_IDX = {"type": "integer", "minimum": 0, "maximum": _SQLITE_INT_MAX}


def _search_description() -> str:
    entries = load_keywords()
    operators = dict.fromkeys(op for e in entries for op in e["operators"])
    lines = [
        "Search the caller's card collection with Scryfall-style query syntax. Bare words "
        "search the card name. Without status:, only owned and ordered cards match; "
        "is:unowned also searches cards not in the collection.",
        "",
        f"Operators: {' '.join(operators)}",
        "",
        "Terms:",
    ]
    for e in entries:
        lines.append(
            f"- {e['canonical']} ({', '.join(e['aliases'])}; {' '.join(e['operators'])}): "
            f"{e['help']}"
        )
    lines += ["", "Examples:", *(f"- {example}" for example in _SEARCH_EXAMPLES)]
    lines += ["", "Call query_help for the vocabulary as data."]
    lines += [
        "",
        "A row counts every copy of one printing, finish, condition and status. Its "
        "deck_id, deck_name, deck_zone, binder_id, binder_name, box_id, box_name, cube_id and cube_name "
        "appear only when they hold for every copy in the row, so a row without them may "
        "still hold placed "
        "copies: is:unassigned counts the free ones (held by no deck or cube, in no binder or box), and get_card lists each copy's deck and cube.",
        "A row's location is the deck, cube, binder, box or order (while in the mail) that "
        "holds its copies, as {kind, id, name}: kind unassigned when nothing holds them, "
        "mixed when they are not all in one place, and null when there is no copy. Its "
        "status is mixed when the copies' statuses differ.",
    ]
    lines += ["", f"Each result also carries the card's rules fields: {_RULES_FIELDS}."]
    return "\n".join(lines)


def _search_cards(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.routes.collection import collection_list

    params = {key: [str(args[key])] for key in ("q", "cursor", "limit") if key in args}
    opened = []

    def get_conn():
        opened.append(tenant.database())
        return opened[-1]

    try:
        found = collection_list(get_conn, params)
        if found.status == 200:
            rows = found.obj["rows"]
            # Added here, not in collection_list: the web payload does not carry them.
            rules = card_rules(
                get_conn(), dict.fromkeys(row["printing_id"] for row in rows))
            rows = [{**row, **rules[row["printing_id"]]} for row in rows]
    finally:
        for conn in opened:
            conn.close()
    if found.status == 400:
        position = found.obj.get("position")
        where = "" if position is None else f" (position {position})"
        raise Refusal(f"{found.obj['error']}{where}")
    if found.status != 200:
        raise RuntimeError(f"collection search answered {found.status}: {found.obj}")
    return {"results": rows, "next_cursor": found.obj["next_cursor"]}


def _query_help(tenant: _Tenant, args: dict) -> dict:
    return {"terms": load_keywords()}


def _get_card(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import card_detail

    with tenant.transaction() as conn:
        printing_id = args.get("printing_id")
        if printing_id is None:
            printing = PrintingRepository(conn).get_by_set_cn(
                args["set"].lower(), args["collector_number"])
            printing_id = None if printing is None else printing.printing_id
        card = None if printing_id is None else card_detail(conn, printing_id)
        if card is None:
            raise Refusal("card not found")
        return {**card, "copies": CollectionRepository(conn).copies_of(printing_id)}


def _copy_repo(conn, copy_id: int) -> tuple[CollectionRepository, CollectionEntry]:
    repo = CollectionRepository(conn)
    entry = repo.get(copy_id)
    if entry is None:
        raise Refusal("copy not found")
    return repo, entry


def _copy_of(repo: CollectionRepository, printing_id: str, copy_id: int) -> dict:
    """The copy as get_card lists it."""
    return next(c for c in repo.copies_of(printing_id) if c["copy_id"] == copy_id)


def _set_copy_status(tenant: _Tenant, args: dict) -> dict:
    copy_id = int(args["copy_id"])
    with tenant.transaction() as conn:
        repo, entry = _copy_repo(conn, copy_id)
        try:
            repo.change_status(
                copy_id, args["status"], sale_price=args.get("sale_price"),
                note=args.get("note", "set over /mcp"))
        except ValueError as e:
            raise Refusal(str(e)) from None
        return {"copy": _copy_of(repo, entry.printing_id, copy_id)}


def _update_copy(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.routes.collection import update_copy_entry

    copy_id = int(args["copy_id"])
    data = {key: value for key, value in args.items() if key != "copy_id"}
    with tenant.transaction() as conn:
        repo, entry = _copy_repo(conn, copy_id)
        try:
            update_copy_entry(conn, entry, data)
        except ValueError as e:
            raise Refusal(str(e)) from None
        return {"copy": _copy_of(repo, entry.printing_id, copy_id)}


def _get_copy_history(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.routes.collection import copy_history

    copy_id = int(args["copy_id"])
    with tenant.transaction() as conn:
        _copy_repo(conn, copy_id)
        return copy_history(conn, copy_id)


def _receive_copy(tenant: _Tenant, args: dict) -> dict:
    copy_id = int(args["copy_id"])
    with tenant.transaction() as conn:
        repo, entry = _copy_repo(conn, copy_id)
        received = int(repo.receive_card(copy_id))
        return {"received": received, "copy": _copy_of(repo, entry.printing_id, copy_id)}


def _get_price_history(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import price_history

    with tenant.transaction() as conn:
        return price_history(conn, args["set"], args["collector_number"])


def _delete_copy(tenant: _Tenant, args: dict) -> dict:
    copy_id = int(args["copy_id"])
    with tenant.transaction() as conn:
        repo, _ = _copy_repo(conn, copy_id)
        try:
            repo.delete_with_lineage(copy_id)
        except ValueError as e:
            raise Refusal(str(e)) from None
        return {"deleted": copy_id}


def _offered_finish(conn, printing_id: str, finish: str | None) -> str:
    from mtg_collector.routes.collection import offered_finish

    try:
        return offered_finish(conn, printing_id, finish)
    except ValueError as e:
        raise Refusal(str(e)) from None


def _add_copy(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.routes.collection import add_copy_entry

    pid = args["printing_id"]
    with tenant.transaction() as conn:
        finish = _offered_finish(conn, pid, args.get("finish"))
        condition = args.get("condition", "Near Mint")
        new_ids = [
            add_copy_entry(conn, CollectionEntry(
                id=None, printing_id=pid, finish=finish, condition=condition,
                source="manual"))["id"]
            for _ in range(args.get("qty", 1))
        ]
        return {"copy_ids": new_ids,
                "copies": [c for c in CollectionRepository(conn).copies_of(pid)
                           if c["copy_id"] in new_ids]}


def _check_get_card(args: dict) -> str | None:
    """One way of naming the card. Kept out of the schema: a tool schema cannot
    carry a top-level oneOf."""
    by_number = {"set", "collector_number"} & set(args)
    if "printing_id" in args and not by_number:
        return None
    if "printing_id" not in args and len(by_number) == 2:
        return None
    return "give either printing_id, or set and collector_number"


def _cards(conn, ids: list[str]) -> dict:
    """What get_card serves for each id, and the ids that are not cards."""
    from mtg_collector.cli.crack_pack_server import card_detail

    cards, missing = {}, []
    for card_id in ids:
        card = card_detail(conn, card_id)
        if card is None:
            missing.append(card_id)
        else:
            cards[card_id] = card
    return {"cards": cards, "missing": missing}


def _prepare_get_cards(args: dict) -> dict:
    """Drop repeated ids, then hold what is left to the batch limit."""
    ids = args.get("ids")
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        return args  # the schema says what is wrong
    ids = list(dict.fromkeys(ids))
    if len(ids) > MAX_CARD_BATCH:
        raise Refusal(f"get_cards takes at most {MAX_CARD_BATCH} ids; got {len(ids)}")
    return {**args, "ids": ids}


def _get_cards(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return _cards(conn, args["ids"])


def _collection_summary(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        decks = DeckRepository(conn)
        counts = decks.copy_counts()
        return {
            "owned_copies": counts["owned"],
            "reserved_copies": counts["reserved"],
            "available_copies": counts["available"],
            "decks": len(decks.list_all()),
            "deck_groups": len(DeckGroupRepository(conn).list_all()),
            "total_value": collection_value(conn)["total_value"],
        }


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


def _unknown_wish() -> Refusal:
    return Refusal("wishlist entry not found")


def _wishlist(conn):
    # Imported here: the shared import block is one every new tool family edits.
    from mtg_collector.db.models import WishlistRepository

    return WishlistRepository(conn)


def _require_wish(repo, entry_id: int) -> dict:
    entry = repo.view(entry_id)
    if entry is None:
        raise _unknown_wish()
    return entry


def _list_wishlist(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return {"entries": _wishlist(conn).list_all(
            fulfilled=args.get("fulfilled"), name=args.get("name"), limit=args.get("limit"))}


def _get_wishlist_entry(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return {"entry": _require_wish(_wishlist(conn), int(args["id"]))}


def _add_wishlist(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.db.wishlist_writes import WishlistRefused, add_entry

    added = []
    with tenant.transaction() as conn:
        for number, entry in enumerate(args["entries"], 1):
            try:
                added.append(add_entry(conn, entry, "mcp"))
            except WishlistRefused as e:
                raise Refusal(f"nothing added: entry {number}: {e}") from None
    return {"entries": added}


def _prepare_update_wishlist_entry(args: dict) -> dict:
    from mtg_collector.db.wishlist_writes import UPDATABLE_FIELDS

    return _refuse_unknown_keys(args, "update_wishlist_entry", ("id", *UPDATABLE_FIELDS))


def _update_wishlist_entry(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.db.wishlist_writes import WishlistRefused, update_entry

    changes = {key: value for key, value in args.items() if key != "id"}
    with tenant.transaction() as conn:
        try:
            entry = update_entry(conn, int(args["id"]), changes)
        except WishlistRefused as e:
            raise Refusal(str(e)) from None
        if entry is None:
            raise _unknown_wish()
        return {"entry": entry}


def _fulfill_wishlist_entry(tenant: _Tenant, args: dict) -> dict:
    entry_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = _wishlist(conn)
        if not repo.fulfill(entry_id):
            raise _unknown_wish()
        return {"entry": repo.view(entry_id)}


def _delete_wishlist_entry(tenant: _Tenant, args: dict) -> dict:
    entry_id = int(args["id"])
    with tenant.transaction() as conn:
        if not _wishlist(conn).delete(entry_id):
            raise _unknown_wish()
    return {"deleted": entry_id}


def _list_decks(tenant: _Tenant, args: dict) -> dict:
    group = args.get("group")
    with tenant.transaction() as conn:
        decks = DeckRepository(conn).list_all()
    if group is not None:
        decks = [d for d in decks if d["deck_group"] == group]
    return {"decks": decks}


def _require_deck(repo: DeckRepository, deck_id: int) -> dict:
    deck = repo.get(deck_id)
    if deck is None:
        raise Refusal("deck not found")
    return deck


def _refuse_unknown_keys(args: dict, tool: str, takes: tuple[str, ...]) -> dict:
    for key in args:
        if key not in takes:
            raise Refusal(f"unknown key '{key}'; {tool} takes {', '.join(takes)}")
    return args


def _patch(args: dict) -> dict:
    """What an update writes: every key given but id, with "" meaning cleared."""
    return {key: None if value == "" else value
            for key, value in args.items() if key != "id"}


def _copy_view(card: dict) -> dict:
    return {
        "copy_id": card["id"],
        "printing_id": card["printing_id"],
        "set_code": card["set_code"],
        "collector_number": card["collector_number"],
        "finish": card["finish"],
    }


def _line_view(card: dict, zone: str) -> dict:
    return {
        "printing_id": card["printing_id"],
        "name": card["name"],
        "set_code": card["set_code"],
        "collector_number": card["collector_number"],
        "zone": zone,
        "finish": card["finish"],
    }


def _deck_view(repo: DeckRepository, deck_id: int) -> dict:
    """The deck and its lines.

    A deck holds every copy its deck_cards rows name, whatever its state. A
    constructed deck's lines are those copies, one line per printing, finish and
    zone. Any other deck keeps its expected-card lines, and each line's
    ``reserved`` and ``copies`` are the copies the deck holds for that printing
    and zone; a held copy matching no expected line is a line of its own, shaped
    like a constructed one.
    """
    deck = _require_deck(repo, deck_id)
    held: dict[tuple, list[dict]] = {}
    for card in repo.get_cards(deck_id):
        if card["id"] is not None:  # the collection entry was deleted
            key = (card["name"], card["printing_id"], card["finish"], card["deck_zone"])
            held.setdefault(key, []).append(card)
    lines = []
    if deck["state_id"] != DECK_STATE_CONSTRUCTED:
        by_slot: dict[tuple, list[dict]] = {}
        for copies in held.values():
            for c in copies:
                by_slot.setdefault((c["printing_id"], c["deck_zone"]), []).append(c)
        for slot in by_slot.values():
            slot.sort(key=lambda c: c["id"])
        for card in repo.get_expected_cards(deck_id):
            slot = by_slot.get((card["printing_id"], card["zone"]), [])
            taken, slot[:] = slot[:card["quantity"]], slot[card["quantity"]:]
            lines.append({**_line_view(card, card["zone"]), "qty": card["quantity"],
                          "reserved": len(taken),
                          "copies": [_copy_view(c) for c in taken]})
        held = {}
        for slot in by_slot.values():
            for c in slot:
                held.setdefault((c["name"], c["printing_id"], c["finish"], c["deck_zone"]), []).append(c)
    lines += [
        {**_line_view(copies[0], copies[0]["deck_zone"]), "qty": len(copies),
         "reserved": len(copies),
         "copies": [_copy_view(c) for c in sorted(copies, key=lambda c: c["id"])]}
        for _, copies in sorted(held.items())
    ]
    return {"deck": deck, "lines": lines}


def _deck_document(conn, deck_id: int) -> dict:
    """The deck view with every line's card and the digest of the two."""
    view = _deck_view(DeckRepository(conn), deck_id)
    ids = list(dict.fromkeys(line["printing_id"] for line in view["lines"]))
    cards = _cards(conn, ids)["cards"]
    return {**view, "cards": cards, "lines_digest": lines_digest(view["lines"], cards)}


def _get_deck(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return _deck_document(conn, int(args["id"]))


def _create_deck(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import DeckCreateRefused, create_deck

    with tenant.transaction() as conn:
        try:
            deck = create_deck(conn, args)
        except DeckCreateRefused as e:
            raise Refusal(str(e)) from None
        return _deck_document(conn, deck["id"])


def _prepare_update_deck(args: dict) -> dict:
    return _refuse_unknown_keys(
        args, "update_deck", ("id", "name", "description", "format", "deck_group"))


def _update_deck(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    data = _patch(args)
    if "name" in data and not (data["name"] or "").strip():
        raise Refusal("name is required")
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        try:
            repo.update(deck_id, data)
        except ValueError as e:
            raise Refusal(str(e)) from None
        return _deck_document(conn, deck_id)


def _set_deck_lines(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    cards = [
        {
            "printing_id": line["printing_id"],
            "quantity": int(line["qty"]),
            "zone": line.get("zone", "mainboard"),
            "finish": line.get("finish"),
        }
        for line in args["lines"]
    ]
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        printings = PrintingRepository(conn)
        seen = set()
        for card in cards:
            if printings.get(card["printing_id"]) is None:
                raise Refusal(f"unknown printing_id {card['printing_id']!r}")
            try:
                card["finish"] = repo._resolve_finish(card["printing_id"], card["finish"])
            except ValueError as e:
                raise Refusal(str(e)) from None
            key = (card["printing_id"], card["zone"], card["finish"])
            if key in seen:
                raise Refusal(
                    f"more than one line for printing_id {card['printing_id']!r} "
                    f"in zone {card['zone']} and finish {card['finish']}")
            seen.add(key)
        missing = repo.assign_copies(deck_id, cards)["missing"]
        if missing:
            short = "\n".join(
                f"- {m['name']} (printing_id {m['printing_id']}, {m['zone']}): "
                f"expected {m['expected']}, found {m['found']}, short {m['short']}"
                for m in missing
            )
            raise Refusal(
                f"nothing changed: not enough free owned copies for these lines\n{short}")
        return _deck_view(repo, deck_id)


def _swap_deck_copy(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        try:
            repo.swap_copy(deck_id, int(args["out_copy_id"]), int(args["in_copy_id"]))
        except ValueError as e:
            raise Refusal(str(e)) from None
        return _deck_view(repo, deck_id)


@contextlib.contextmanager
def _deck_transaction(tenant: _Tenant, deck_id: int):
    """A transaction on a deck that exists; the repository's refusals are the tool's."""
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        try:
            yield repo
        except ValueError as e:
            raise Refusal(str(e)) from None


def _add_deck_copies(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_transaction(tenant, deck_id) as repo:
        repo.add_cards(deck_id, [int(i) for i in args["copy_ids"]],
                       zone=args.get("zone", "mainboard"))
        return _deck_view(repo, deck_id)


def _remove_deck_copies(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_transaction(tenant, deck_id) as repo:
        removed = repo.remove_cards(deck_id, [int(i) for i in args["copy_ids"]])
        return {"removed": removed, **_deck_view(repo, deck_id)}


def _move_deck_copies(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_transaction(tenant, deck_id) as repo:
        repo.move_cards([int(i) for i in args["copy_ids"]], deck_id,
                        zone=args.get("zone", "mainboard"))
        return _deck_view(repo, deck_id)


def _release_deck(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        released = repo.release(deck_id)
        return {"released": released, "deck": repo.get(deck_id)}


def _delete_deck(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        if not DeckRepository(conn).delete(int(args["id"])):
            raise Refusal("deck not found")
    return {"ok": True}


_BASIC_COUNT = {"type": "integer", "minimum": 0, "maximum": 1000}

_STRING_LIST = {"type": "array", "items": _STRING, "minItems": 1, "maxItems": 200}


@contextlib.contextmanager
def _deck_builder(tenant: _Tenant):
    """The commander deck service; its refusals are the tool's."""
    from mtg_collector.services.deck_builder import DeckBuilderService

    with tenant.transaction() as conn:
        try:
            yield DeckBuilderService(conn)
        except ValueError as e:
            raise Refusal(str(e)) from None


def _find_commanders(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        return {"commanders": svc.find_commanders(args["q"])}


def _browse_commanders(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        return {"commanders": svc.browse_commanders(args)}


def _start_commander_deck(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        return svc.create_deck(args["commander_oracle_id"])


def _get_commander_deck(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        return svc.search_context(int(args["id"]))


def _save_deck_plan(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_builder(tenant) as svc:
        _require_deck(svc.repo, deck_id)
        if "plan" in args:
            svc.save_plan(deck_id, args["plan"])
        if "sub_plans" in args:
            svc.save_sub_plans(deck_id, args["sub_plans"])
        return {"ok": True}


def _add_commander_card(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        return svc.add_card(int(args["id"]), int(args["collection_id"]), args["categories"])


def _add_basic_lands(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.services.deck_builder import parse_basic_counts

    with _deck_builder(tenant) as svc:
        return svc.add_basics(int(args["id"]), parse_basic_counts(args))


def _bling_deck(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with _deck_builder(tenant) as svc:
        _require_deck(svc.repo, deck_id)
        return svc.bling_upgrade(deck_id, dry_run=args.get("dry_run", False))


def _analyze_mana(tenant: _Tenant, args: dict) -> dict:
    with _deck_builder(tenant) as svc:
        return svc.mana_analysis(int(args["id"]))


def _find_cards_by_name(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.services.card_lookup import cards_by_name

    name = args["name"].strip()
    if not name:
        raise Refusal("name is required")
    with tenant.transaction() as conn:
        return {"cards": cards_by_name(conn, name)}


def _find_jumpstart_cards(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.services.jumpstart import find_cards

    with tenant.transaction() as conn:
        return {"cards": find_cards(conn, args)}


def _find_printings_by_name(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.services.jumpstart import printings_by_name

    with tenant.transaction() as conn:
        return {"printings": printings_by_name(conn, args["names"])}


def _insert_jumpstart_deck(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.services.jumpstart import JumpstartRefused, insert_deck

    with tenant.transaction() as conn:
        try:
            return insert_deck(conn, args)
        except JumpstartRefused as e:
            raise Refusal(str(e)) from None


def _remove_planned_cards(tenant: _Tenant, args: dict) -> dict:
    deck_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = DeckRepository(conn)
        _require_deck(repo, deck_id)
        removed = repo.remove_expected_cards(deck_id, args["printing_ids"])
        return {"removed": removed, **_deck_view(repo, deck_id)}


def _validate_deck(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        result = DeckRepository(conn).validate(int(args["id"]))
    if result is None:
        raise Refusal("deck not found")
    return result


_BINDER_TEXT_FIELDS = ("name", "description", "color", "binder_type", "storage_location")
_BINDER_FIELDS = (*_BINDER_TEXT_FIELDS, "slots_per_page")

_BINDER_PROPERTIES = {
    "name": _STRING,
    **{name: {"type": ["string", "null"]} for name in _BINDER_TEXT_FIELDS if name != "name"},
    "slots_per_page": {"type": "integer", "minimum": 1},
}

_POSITION = {"type": ["integer", "null"], "minimum": 1}

_BINDER_COPIES = _object(
    {"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
    ("id", "copy_ids"))


@contextlib.contextmanager
def _binder_transaction(tenant: _Tenant):
    """The repository's refusals are the tool's; either way nothing is kept."""
    with tenant.transaction() as conn:
        try:
            yield BinderRepository(conn)
        except (BinderNotFound, ValueError) as e:
            raise Refusal(str(e)) from None


def _binder_document(repo: BinderRepository, binder_id: int) -> dict:
    """The binder and its copies, as the Binders page shows them."""
    binder = repo.get(binder_id)
    if binder is None:
        raise BinderNotFound()
    copies = [{"copy_id": c.pop("id"), **c} for c in repo.get_cards(binder_id)]
    return {"binder": binder, "copies": copies}


def _list_binders(tenant: _Tenant, args: dict) -> dict:
    with _binder_transaction(tenant) as repo:
        return {"binders": repo.list_all()}


def _get_binder(tenant: _Tenant, args: dict) -> dict:
    with _binder_transaction(tenant) as repo:
        return _binder_document(repo, int(args["id"]))


def _create_binder(tenant: _Tenant, args: dict) -> dict:
    with _binder_transaction(tenant) as repo:
        binder = Binder(id=None, **{k: args.get(k) for k in _BINDER_FIELDS})
        return _binder_document(repo, repo.add(binder))


def _prepare_update_binder(args: dict) -> dict:
    return _refuse_unknown_keys(args, "update_binder", ("id", *_BINDER_FIELDS))


def _update_binder(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        repo.update(binder_id, _patch(args))
        return _binder_document(repo, binder_id)


def _delete_binder(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        if not repo.delete(binder_id):
            raise BinderNotFound()
        return {"deleted": binder_id}


def _set_binder_position(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        repo.set_position(binder_id, int(args["copy_id"]), args["page"], args["slot"])
        return _binder_document(repo, binder_id)


def _add_binder_copies(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        repo.add_cards(binder_id, args["copy_ids"])
        return _binder_document(repo, binder_id)


def _remove_binder_copies(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        repo.remove_cards(binder_id, args["copy_ids"])
        return _binder_document(repo, binder_id)


def _move_binder_copies(tenant: _Tenant, args: dict) -> dict:
    binder_id = int(args["id"])
    with _binder_transaction(tenant) as repo:
        repo.move_cards(args["copy_ids"], binder_id, binder_copies_only=True)
        return _binder_document(repo, binder_id)


def _unknown_group(group) -> Refusal:
    return Refusal(f"not found: deck group {group}")


def _group_view(repo: DeckGroupRepository, group_id: int) -> dict:
    group = repo.get(group_id)
    if group is None:
        raise _unknown_group(group_id)
    return {"group": group, "decks": repo.decks_of(group_id)}


@contextlib.contextmanager
def _group_transaction(tenant: _Tenant):
    """The repository's refusals are the tool's; either way nothing is kept."""
    with tenant.transaction() as conn:
        try:
            yield DeckGroupRepository(conn)
        except ValueError as e:
            raise Refusal(str(e)) from None


def _list_groups(tenant: _Tenant, args: dict) -> dict:
    with _group_transaction(tenant) as repo:
        return {"groups": repo.list_all()}


def _get_group(tenant: _Tenant, args: dict) -> dict:
    if not {"id", "name"} & set(args):
        raise Refusal("give the group's 'id' or 'name'")
    with _group_transaction(tenant) as repo:
        if "id" in args:
            return _group_view(repo, int(args["id"]))
        for group in repo.list_all():
            if group["name"] == args["name"]:
                return _group_view(repo, group["id"])
        raise _unknown_group(args["name"])


def _create_group(tenant: _Tenant, args: dict) -> dict:
    with _group_transaction(tenant) as repo:
        return _group_view(repo, repo.add(args))


def _prepare_update_group(args: dict) -> dict:
    return _refuse_unknown_keys(args, "update_group", ("id", "name", "description", "format"))


def _update_group(tenant: _Tenant, args: dict) -> dict:
    group_id = int(args["id"])
    data = _patch(args)
    with _group_transaction(tenant) as repo:
        if repo.get(group_id) is None:
            raise _unknown_group(group_id)
        repo.update(group_id, data)
        return _group_view(repo, group_id)


def _prepare_delete_group(args: dict) -> dict:
    if args.get("decks") not in tuple(_GROUP_DELETE_MODES):
        raise Refusal(
            '\'decks\' is required: "ungroup" keeps the decks, '
            '"delete" deletes them with the group')
    return args


def _delete_group(tenant: _Tenant, args: dict) -> dict:
    group_id = int(args["id"])
    with _group_transaction(tenant) as repo:
        done = repo.delete(group_id, _GROUP_DELETE_MODES[args["decks"]])
        if done is None:
            raise _unknown_group(group_id)
        return {"deleted": group_id, **done}


_BOX_COPY_FIELDS = (
    "printing_id", "name", "set_code", "set_name", "collector_number", "finish",
    "condition", "status",
)


@contextlib.contextmanager
def _box_transaction(tenant: _Tenant):
    """The repository's refusals are the tool's; either way nothing is kept."""
    with tenant.transaction() as conn:
        try:
            yield BoxRepository(conn)
        except BoxNotFound as e:
            raise Refusal(f"not found: {e}") from None
        except ValueError as e:
            raise Refusal(str(e)) from None


def _box_document(repo: BoxRepository, box_id: int) -> dict:
    box = repo.get(box_id)
    if box is None:
        raise BoxNotFound(box_id)
    copies = [{"copy_id": c["id"], **{k: c[k] for k in _BOX_COPY_FIELDS}}
              for c in repo.get_cards(box_id)]
    return {"box": box, "copies": copies}


def _list_boxes(tenant: _Tenant, args: dict) -> dict:
    with _box_transaction(tenant) as repo:
        return {"boxes": repo.list_all()}


def _get_box(tenant: _Tenant, args: dict) -> dict:
    with _box_transaction(tenant) as repo:
        return _box_document(repo, int(args["id"]))


def _create_box(tenant: _Tenant, args: dict) -> dict:
    with _box_transaction(tenant) as repo:
        box_id = repo.add(Box(id=None, name=args["name"],
                              description=args.get("description")))
        return _box_document(repo, box_id)


def _prepare_update_box(args: dict) -> dict:
    return _refuse_unknown_keys(args, "update_box", ("id", "name", "description"))


def _update_box(tenant: _Tenant, args: dict) -> dict:
    box_id = int(args["id"])
    with _box_transaction(tenant) as repo:
        if not repo.update(box_id, _patch(args)):
            raise BoxNotFound(box_id)
        return _box_document(repo, box_id)


def _delete_box(tenant: _Tenant, args: dict) -> dict:
    box_id = int(args["id"])
    with _box_transaction(tenant) as repo:
        if not repo.delete(box_id):
            raise BoxNotFound(box_id)
        return {"deleted": box_id}


def _add_box_copies(tenant: _Tenant, args: dict) -> dict:
    box_id = int(args["id"])
    with _box_transaction(tenant) as repo:
        repo.add_cards(box_id, [int(i) for i in args["copy_ids"]])
        return _box_document(repo, box_id)


def _remove_box_copies(tenant: _Tenant, args: dict) -> dict:
    box_id = int(args["id"])
    with _box_transaction(tenant) as repo:
        repo.remove_cards(box_id, [int(i) for i in args["copy_ids"]])
        return _box_document(repo, box_id)


def _move_box_copies(tenant: _Tenant, args: dict) -> dict:
    targets = {k: int(args[k]) for k in ("box_id", "binder_id") if k in args}
    if len(targets) != 1:
        raise Refusal("give exactly one of box_id or binder_id")
    with tenant.transaction() as conn:
        try:
            moved = move_copies(conn, [int(i) for i in args["copy_ids"]], **targets)
        except ValueError as e:
            raise Refusal(str(e)) from None
        return {"moved": moved, **targets}


def _unknown_cube(cube_id) -> Refusal:
    return Refusal(f"not found: cube {cube_id}")


@contextlib.contextmanager
def _cube_transaction(tenant: _Tenant):
    """The repository's refusals are the tool's; either way nothing is kept."""
    with tenant.transaction() as conn:
        try:
            yield CubeRepository(conn)
        except ValueError as e:
            raise Refusal(str(e)) from None


def _cube_document(repo: CubeRepository, cube_id: int) -> dict:
    document = repo.document(cube_id)
    if document is None:
        raise _unknown_cube(cube_id)
    return {"cube": document}


def _list_cubes(tenant: _Tenant, args: dict) -> dict:
    with _cube_transaction(tenant) as repo:
        return {"cubes": repo.list_all()}


def _get_cube(tenant: _Tenant, args: dict) -> dict:
    with _cube_transaction(tenant) as repo:
        return _cube_document(repo, int(args["id"]))


def _create_cube(tenant: _Tenant, args: dict) -> dict:
    with _cube_transaction(tenant) as repo:
        return _cube_document(repo, repo.add(args))


def _prepare_update_cube(args: dict) -> dict:
    return _refuse_unknown_keys(args, "update_cube",
                                ("id", "name", "description", "storage_location"))


def _update_cube(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if not repo.update(cube_id, _patch(args)):
            raise _unknown_cube(cube_id)
        return _cube_document(repo, cube_id)


def _prepare_delete_cube(args: dict) -> dict:
    if args.get("packs") not in CUBE_PACK_MODES:
        raise Refusal(
            '\'packs\' is required: "detach" keeps the decks as standalone decks with '
            'their copies, "delete" deletes them and frees their copies')
    return _refuse_unknown_keys(args, "delete_cube", ("id", "packs"))


def _delete_cube(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if not repo.delete(cube_id, args["packs"]):
            raise _unknown_cube(cube_id)
        return {"deleted": cube_id}


def _set_cube_list(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.set_list(cube_id, args["lines"])
        return _cube_document(repo, cube_id)


def _set_cube_line(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.set_line(cube_id, args["oracle_id"], args["qty"], args.get("printing_id"))
        return _cube_document(repo, cube_id)


def _hold_cube_copies(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.hold_copies(cube_id, args["copy_ids"])
        return _cube_document(repo, cube_id)


def _release_cube_copies(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.release_copies(cube_id, args["copy_ids"])
        return _cube_document(repo, cube_id)


def _add_cube_packs(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.add_packs(cube_id, args["deck_ids"])
        return _cube_document(repo, cube_id)


def _remove_cube_packs(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.remove_packs(cube_id, args["deck_ids"])
        return _cube_document(repo, cube_id)


def _build_cube_list(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["id"])
    with _cube_transaction(tenant) as repo:
        if repo.get(cube_id) is None:
            raise _unknown_cube(cube_id)
        repo.build_from_rule(cube_id, args["set_code"], args["no_basics"], args["qty"])
        return _cube_document(repo, cube_id)


@contextlib.contextmanager
def _ingest_transaction(tenant: _Tenant):
    """A transaction whose refusals, from an ingest step, are the tool's."""
    from mtg_collector.cli.crack_pack_server import IngestRefused

    with tenant.transaction() as conn:
        try:
            yield conn
        except IngestRefused as e:
            raise Refusal(str(e)) from None


def _photo_bytes(args: dict) -> tuple[str, bytes]:
    """The filename and bytes of the image a call carries."""
    from mtg_collector.cli.crack_pack_server import IMAGE_EXTENSIONS

    name = args["filename"]
    if "/" in name or "\\" in name or "\0" in name:
        raise Refusal(f"filename must be a plain filename, not {name!r}")
    if Path(name).suffix.lower() not in IMAGE_EXTENSIONS:
        raise Refusal(f"filename must end in {', '.join(IMAGE_EXTENSIONS)}")
    try:
        data = base64.b64decode(args["image"], validate=True)
    except (binascii.Error, ValueError):
        raise Refusal("image is not valid base64") from None
    if not data:
        raise Refusal("image is empty")
    return name, data


def _require_recognition(tenant: _Tenant, what: str) -> None:
    from mtg_collector.cli.crack_pack_server import IngestRefused, require_recognition

    try:
        require_recognition(tenant.tenant_id, what)
    except IngestRefused as e:
        raise Refusal(str(e)) from None


def _upload_photo(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import add_ingest_image
    from mtg_collector.tenancy import images as image_store

    _require_recognition(tenant, "card identification")
    name, data = _photo_bytes(args)
    set_hint = (args.get("set_hint") or "").strip() or None
    with _ingest_transaction(tenant) as conn:
        try:
            added = add_ingest_image(
                conn, tenant.db_path, tenant.tenant_id, name, data, set_hint)
        except image_store.ImageExists:
            raise Refusal(
                f"an image named {name!r} is already stored; use another filename") from None
    return {"id": added["id"]}


def _get_photo(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import photo_view

    with _ingest_transaction(tenant) as conn:
        return photo_view(conn, int(args["id"]))


def _list_photos(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import (
        pending_disambiguation,
        recent_ingest_images,
    )

    with _ingest_transaction(tenant) as conn:
        if args.get("disambiguation"):
            return {"cards": pending_disambiguation(conn)}
        return {"photos": recent_ingest_images(conn)}


def _require_recognised(photo: dict) -> None:
    if photo["status"] in ("READY_FOR_OCR", "PROCESSING", "ERROR"):
        raise Refusal(f"photo {photo['id']} is not recognised (status {photo['status']})")


def _review_card(conn, photo: dict, card_idx: int) -> dict:
    """The photo's card a review call names, once recognition has produced it."""
    _require_recognised(photo)
    if card_idx >= len(photo["cards"]):
        raise Refusal(
            f"photo {photo['id']} has no card_idx {card_idx}; it has "
            f"{len(photo['cards'])} card(s), numbered from 0")
    card = photo["cards"][card_idx]
    if card["state"] == "already_ingested":
        raise Refusal(
            f"card_idx {card_idx} was filed from an earlier upload of this image; "
            "change it on that photo")
    return card


def _chosen_finish(conn, printing_id: str, finish: str | None) -> str:
    """The finish asked for, else the one recognition would pick: nonfoil if offered."""
    printing = PrintingRepository(conn).get(printing_id)
    if finish is None and printing is not None and len(printing.finishes) > 1:
        finish = "nonfoil" if "nonfoil" in printing.finishes else printing.finishes[0]
    return _offered_finish(conn, printing_id, finish)


def _confirm_photo_cards(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import (
        confirm_card,
        file_ingest_images,
        photo_view,
    )

    image_id = int(args["id"])
    with _ingest_transaction(tenant) as conn:
        photo = photo_view(conn, image_id)
        _require_recognised(photo)
        # Every choice is judged before any is written: the steps commit as they go.
        choices = {}
        for choice in args.get("cards", []):
            card_idx = int(choice["card_idx"])
            card = _review_card(conn, photo, card_idx)
            if card_idx in choices:
                raise Refusal(f"card_idx {card_idx} is given twice")
            printing_id = choice["printing_id"]
            finish = _chosen_finish(conn, printing_id, choice.get("finish"))
            if card["copy_id"] is not None:
                if (printing_id, finish) != (card["printing_id"], card["finish"]):
                    raise Refusal(
                        f"card_idx {card_idx} is already in the collection as copy "
                        f"{card['copy_id']}; change it with correct_photo_card")
                continue
            choices[card_idx] = (printing_id, finish)
        for card_idx, (printing_id, finish) in choices.items():
            confirm_card(conn, image_id, card_idx, printing_id, finish)
        _, copy_ids = file_ingest_images(conn, image_id)
        return {"copy_ids": copy_ids, "photo": photo_view(conn, image_id)}


def _correct_photo_card(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import correct_card, photo_view

    image_id, card_idx = int(args["id"]), int(args["card_idx"])
    with _ingest_transaction(tenant) as conn:
        _review_card(conn, photo_view(conn, image_id), card_idx)
        finish = _chosen_finish(conn, args["printing_id"], args.get("finish"))
        correct_card(conn, image_id, card_idx, args["printing_id"], finish)
        return photo_view(conn, image_id)


def _skip_photo_card(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import photo_view, skip_card

    image_id, card_idx = int(args["id"]), int(args["card_idx"])
    with _ingest_transaction(tenant) as conn:
        card = _review_card(conn, photo_view(conn, image_id), card_idx)
        if card["copy_id"] is not None:
            raise Refusal(
                f"card_idx {card_idx} is already in the collection as copy {card['copy_id']}; "
                "change it with correct_photo_card or remove it with delete_copy")
        skip_card(conn, image_id, card_idx)
        return photo_view(conn, image_id)


def _delete_photo(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import delete_image

    image_id = int(args["id"])
    with _ingest_transaction(tenant) as conn:
        delete_image(conn, tenant.tenant_id, image_id)
    return {"deleted": image_id}


def _reset_photo(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import photo_view, reset_image

    # Refused before the copies are removed: without a key nothing would re-identify them.
    _require_recognition(tenant, "card identification")
    image_id = int(args["id"])
    with _ingest_transaction(tenant) as conn:
        reset_image(conn, tenant.db_path, tenant.tenant_id, image_id)
        return photo_view(conn, image_id)


def _refinish_photo(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import photo_view, refinish_image

    image_id = int(args["id"])
    with _ingest_transaction(tenant) as conn:
        # Card detail offers Refinish from a filed copy only. On any other photo it
        # would mark an undecided or unrecognised one DONE.
        if not any(c["state"] == "filed" for c in photo_view(conn, image_id)["cards"]):
            raise Refusal(f"photo {image_id} has no filed card to refinish")
        refinish_image(conn, image_id)
        return photo_view(conn, image_id)


def _detect_corners(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import IngestRefused, detect_card_corners

    _require_recognition(tenant, "corner detection")
    name, data = _photo_bytes(args)
    opened = []

    def connect():
        opened.append(tenant.database())
        return opened[-1]

    try:
        return detect_card_corners(connect, tenant.tenant_id, name, data)
    except IngestRefused as e:
        raise Refusal(str(e)) from None
    finally:
        for conn in opened:
            conn.close()


def _commit_corners(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import commit_corner_cards

    # The page always sends one: a commit is always one batch.
    batch_uuid = args.get("batch_uuid") or str(uuid.uuid4())
    with _ingest_transaction(tenant) as conn:
        printings = PrintingRepository(conn)
        for card in args["cards"]:
            if printings.get(card["printing_id"]) is None:
                raise Refusal(f"unknown printing_id {card['printing_id']!r}")
        result = commit_corner_cards(conn, tenant.tenant_id, {**args, "batch_uuid": batch_uuid})
    return {**result, "batch_uuid": batch_uuid}


def _require_order(repo: OrderRepository, order_id: int) -> None:
    if repo.get(order_id) is None:
        raise Refusal("order not found")


def _order_document(repo: OrderRepository, order_id: int) -> dict:
    """The order and its copies, as the Order detail page shows them."""
    order = repo.get(order_id)
    if order is None:
        raise Refusal("order not found")
    return {
        "order": asdict(order),
        "copies": [
            {"copy_id": c["id"], **{k: c[k] for k in _ORDER_COPY_FIELDS}}
            for c in repo.get_order_cards(order_id)
        ],
    }


def _add_lines(conn, order_id: int, args: dict) -> None:
    """Add the call's lines as ordered copies, held by its cube_id where it names one."""
    cube_id = args.get("cube_id")
    cubes = CubeRepository(conn)
    if cube_id is not None and cubes.get(int(cube_id)) is None:
        raise _unknown_cube(cube_id)
    repo = OrderRepository(conn)
    copy_ids = []
    for line in args["lines"]:
        finish = _offered_finish(conn, line["printing_id"], line.get("finish"))
        for _ in range(int(line.get("qty", 1))):
            copy_ids.append(repo.add_card(
                order_id, line["printing_id"], finish,
                line.get("condition", "Near Mint"), line.get("price")))
    if cube_id is not None:
        cubes.hold_copies(int(cube_id), copy_ids)


def _list_orders(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return {"orders": OrderRepository(conn).list_all()}


def _get_order(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return _order_document(OrderRepository(conn), int(args["id"]))


def _create_order(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        repo = OrderRepository(conn)
        order = Order(id=None, **{k: args.get(k) for k in OrderRepository.EDITABLE_FIELDS})
        existing = repo.find(order.order_number, order.seller_name)
        if existing is not None:
            raise Refusal(
                f"order number {order.order_number!r} from this seller is already order "
                f"{existing.id}; add copies to it with add_order_copies")
        order_id = repo.add(order)
        repo.add_batch(order_id, order)
        _add_lines(conn, order_id, args)
        return _order_document(repo, order_id)


def _prepare_update_order(args: dict) -> dict:
    return _refuse_unknown_keys(
        args, "update_order", ("id", *OrderRepository.EDITABLE_FIELDS))


def _update_order(tenant: _Tenant, args: dict) -> dict:
    order_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = OrderRepository(conn)
        _require_order(repo, order_id)
        repo.update_fields(order_id, _patch(args))
        return _order_document(repo, order_id)


def _add_order_copies(tenant: _Tenant, args: dict) -> dict:
    order_id = int(args["id"])
    with tenant.transaction() as conn:
        repo = OrderRepository(conn)
        _require_order(repo, order_id)
        _add_lines(conn, order_id, args)
        return _order_document(repo, order_id)


def _receive_order(tenant: _Tenant, args: dict) -> dict:
    order_id = int(args["id"])
    copy_ids = args.get("copy_ids")
    if copy_ids is not None:
        copy_ids = [int(i) for i in copy_ids]
    with tenant.transaction() as conn:
        repo = OrderRepository(conn)
        _require_order(repo, order_id)
        received = repo.receive_order(order_id, card_ids=copy_ids)
        return {"received": received, **_order_document(repo, order_id)}


def _delete_order(tenant: _Tenant, args: dict) -> dict:
    order_id = int(args["id"])
    with tenant.transaction() as conn:
        try:
            if not OrderRepository(conn).delete(order_id):
                raise Refusal("order not found")
        except ValueError as e:
            raise Refusal(str(e)) from None
    return {"deleted": order_id}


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
        return booster_sheets(generator, conn, set_code, product)


_BOOSTER_PROPERTIES = {"set_code": _STRING, "product": _STRING}

_BOOSTER_HELP = (
    "list_sets' booster_sets names the sets and each one's products (such as play or "
    "collector)."
)


@contextlib.contextmanager
def _sealed_transaction(tenant: _Tenant):
    """The shared functions' and the repository's refusals are the tool's."""
    with tenant.transaction() as conn:
        try:
            yield conn
        except ValueError as e:
            raise Refusal(str(e)) from None


def _require_entry(conn, entry_id: int) -> dict:
    found = sealed.list_entries(conn, entry_id=entry_id)
    if not found:
        raise Refusal(f"not found: sealed entry {entry_id}")
    return found[0]


def _search_sealed_products(tenant: _Tenant, args: dict) -> dict:
    if not (args.get("q") or args.get("set_code")):
        raise Refusal("give q or set_code")
    with _sealed_transaction(tenant) as conn:
        return {"products": sealed.search_products(conn, **args)}


def _get_sealed_product(tenant: _Tenant, args: dict) -> dict:
    with _sealed_transaction(tenant) as conn:
        found = {"product": sealed.product_detail(conn, args["uuid"]),
                 "contents": sealed.product_contents(conn, args["uuid"])}
        if found["product"]["subtype"] == "jumpstart":
            found["jumpstart_themes"] = sealed.jumpstart_themes(
                conn, found["product"]["set_code"])
        return found


def _list_sealed(tenant: _Tenant, args: dict) -> dict:
    with _sealed_transaction(tenant) as conn:
        return {"entries": sealed.list_entries(conn, **args),
                "totals": SealedCollectionRepository(conn).stats()}


def _get_sealed(tenant: _Tenant, args: dict) -> dict:
    with _sealed_transaction(tenant) as conn:
        return {"entry": _require_entry(conn, int(args["id"]))}


def _add_sealed(tenant: _Tenant, args: dict) -> dict:
    with _sealed_transaction(tenant) as conn:
        added = sealed.add_entry(conn, args)
        return {"entry": _require_entry(conn, added["id"])}


def _prepare_update_sealed(args: dict) -> dict:
    return _refuse_unknown_keys(args, "update_sealed", ("id", *sealed.EDITABLE_FIELDS))


def _update_sealed(tenant: _Tenant, args: dict) -> dict:
    entry_id = int(args["id"])
    with _sealed_transaction(tenant) as conn:
        _require_entry(conn, entry_id)
        sealed.update_entry(conn, entry_id, _patch(args))
        return {"entry": _require_entry(conn, entry_id)}


def _dispose_sealed(tenant: _Tenant, args: dict) -> dict:
    ids = [int(i) for i in args["ids"]]
    quantity = args.get("quantity")
    if quantity is not None and len(ids) > 1:
        raise Refusal("quantity splits one entry; give one id with it")
    with _sealed_transaction(tenant) as conn:
        repo = SealedCollectionRepository(conn)
        if len(ids) > 1:
            return repo.bulk_dispose(ids, args["status"], sale_price=args.get("sale_price"))
        _require_entry(conn, ids[0])
        repo.dispose(ids[0], args["status"], sale_price=args.get("sale_price"),
                     quantity=None if quantity is None else int(quantity))
        return {"disposed": ids, "skipped": []}


def _delete_sealed(tenant: _Tenant, args: dict) -> dict:
    entry_id = int(args["id"])
    with _sealed_transaction(tenant) as conn:
        if not SealedCollectionRepository(conn).delete(entry_id):
            raise Refusal(f"not found: sealed entry {entry_id}")
    return {"deleted": entry_id}


def _open_sealed(tenant: _Tenant, args: dict) -> dict:
    action = sealed.crack_entry if "deck_name" in args else sealed.open_product
    with _sealed_transaction(tenant) as conn:
        return action(conn, args)


_NULLABLE_STRING = {"type": ["string", "null"]}
_NULLABLE_NUMBER = {"type": ["number", "null"]}

_ORDER_PROPERTIES = {
    **{name: _NULLABLE_STRING for name in OrderRepository.EDITABLE_FIELDS},
    **{name: _NULLABLE_NUMBER for name in ("subtotal", "shipping", "tax", "total")},
}

_ORDER_LINES = {
    "type": "array",
    "minItems": 1,
    "items": _object(
        {
            "printing_id": _STRING,
            "finish": _STRING,
            "condition": {**_STRING, "enum": list(CONDITIONS)},
            "qty": {"type": "integer", "minimum": 1, "maximum": 1000},
            "price": _NULLABLE_NUMBER,
        },
        ("printing_id",),
    ),
}

_ORDER_LINES_HELP = (
    "Each line adds qty (default 1) ordered copies of a printing_id, at price each "
    "(stored as the purchase price); condition defaults to Near Mint, and finish to the "
    "printing's only finish (a printing with several needs finish given). Any bad line "
    "refuses the whole call and nothing is added."
)

_ORDER_CUBE_HELP = (
    "With cube_id, that cube holds every copy this call creates from the start, on order "
    "(as hold_cube_copies would), and keeps it when received; an unknown cube refuses the "
    "whole call. Without it, the new copies are held by nothing."
)

_LINE = _object(
    {
        "printing_id": _STRING,
        "qty": {"type": "integer", "minimum": 1, "maximum": 1000},
        "zone": {"type": "string", "enum": ZONES, "default": "mainboard"},
        "finish": _STRING,
    },
    ("printing_id", "qty"),
)

_COPY_IDS = {"type": "array", "items": _ID, "minItems": 1}
_ZONE = {"type": "string", "enum": ZONES, "default": "mainboard"}

_CUBE_LINE = _object(
    {"oracle_id": _STRING, "qty": {"type": "integer", "minimum": 1, "maximum": 1000},
     "printing_id": _NULLABLE_STRING},
    ("oracle_id", "qty"),
)

_SEALED_STATUSES = sorted(set().union(*SealedCollectionRepository.VALID_TRANSITIONS.values()))
_SEALED_STATUS_RULE = "; ".join(
    f"{source} to {', '.join(sorted(targets))}"
    for source, targets in SealedCollectionRepository.VALID_TRANSITIONS.items())
_SEALED_CONDITION = {**_STRING, "enum": list(CONDITIONS)}
_SEALED_QUANTITY = {"type": "integer", "minimum": 1, "maximum": 1000}
_SEALED_PURCHASE = {
    "quantity": _SEALED_QUANTITY, "condition": _SEALED_CONDITION,
    "purchase_price": _NULLABLE_NUMBER, "purchase_date": _NULLABLE_STRING,
    "source": _NULLABLE_STRING, "seller_name": _NULLABLE_STRING, "notes": _NULLABLE_STRING,
}

TOOLS = (
    ToolSpec(
        "search_cards", _search_description(),
        _object(
            {"q": _STRING, "cursor": _STRING, "limit": {"type": "integer"}}, ("q",)),
        _search_cards),
    ToolSpec(
        "get_card",
        "One printing's card data and prices, named either by printing_id or by set and "
        f"collector_number together. The card's rules fields are {_RULES_FIELDS}. Also "
        "copies: the caller's copies of this printing, each with copy_id, finish, "
        "condition, status, purchase_price, deck_id and deck_name (null when on no deck), binder_id and "
        "binder_name (null when in no binder), box_id and box_name (null when in no box), "
        "cube_id and cube_name (null when no cube "
        "holds it), and reserved (true when a constructed deck or a cube holds it).",
        _object({"printing_id": _STRING, "set": _STRING, "collector_number": _STRING}),
        _get_card),
    ToolSpec(
        "set_copy_status",
        "Set one copy's collection status (see get_card for copy_ids). The changes allowed "
        f"are: {_STATUS_RULE}. Setting the status a copy already has is accepted and logs "
        "nothing; any other change is refused. A copy that leaves owned drops out of "
        "search_cards' default view and is:unassigned, and shows under status:<new>. "
        "sale_price is stored on the copy and note is the history entry's note (\"set over "
        "/mcp\" without one). Every change is logged. A copy a deck or cube holds is refused, "
        "naming the holder, until it is released.",
        _object({"copy_id": _ID, "status": {**_STRING, "enum": list(STATUS_ORDER)},
                 "sale_price": {"type": "number"}, "note": _STRING},
                ("copy_id", "status")),
        _set_copy_status),
    ToolSpec(
        "update_copy",
        "Correct one copy, as the card page does: its printing_id, finish, condition and "
        "purchase_price. Partial: an absent key is left unchanged, and purchase_price null "
        "clears it. finish must be one the printing (the new one, when printing_id is also "
        "given) offers. A new printing_id with no finish gives the copy that printing's "
        "only finish, or keeps the copy's finish when the printing offers it, and is "
        "refused otherwise. Returns the copy as get_card lists it.",
        _object({"copy_id": _ID, "printing_id": _STRING, "finish": _STRING,
                 "condition": {**_STRING, "enum": list(CONDITIONS)},
                 "purchase_price": {"type": ["number", "null"]}},
                ("copy_id",)),
        _update_copy),
    ToolSpec(
        "get_copy_history",
        "One copy's history: status_history (each status change), movement_history (each "
        "move between decks, binders and boxes), and combined, the two in time order.",
        _object({"copy_id": _ID}, ("copy_id",)), _get_copy_history),
    ToolSpec(
        "get_price_history",
        "One printing's price history, named by set and collector_number: a list of date "
        "and price, oldest first, under one key per source and price type (for example "
        "tcgplayer_normal). Empty when no price was ever recorded.",
        _object({"set": _STRING, "collector_number": _STRING}, ("set", "collector_number")),
        _get_price_history),
    ToolSpec(
        "receive_copy",
        "Mark one ordered copy as arrived: it becomes owned. A copy that is not ordered is "
        "left as it is. Returns received (1 or 0) and the copy as get_card lists it. To "
        "receive a whole order use receive_order.",
        _object({"copy_id": _ID}, ("copy_id",)), _receive_copy),
    ToolSpec(
        "delete_copy",
        "Delete one copy from the collection for good, with its ingest lineage, as the "
        "website's delete does. Only an owned or ordered copy that no deck or cube holds "
        "can be deleted, except that an ordered copy a cube holds can be (and leaves the "
        "cube); to record that a copy was sold, traded, lost or the like, use "
        "set_copy_status.",
        _object({"copy_id": _ID}, ("copy_id",)),
        _delete_copy),
    ToolSpec(
        "add_copy",
        "Add owned copies of a printing to the caller's collection, the way the website's "
        "add does. qty defaults to 1 and condition to Near Mint. finish defaults to the "
        "printing's only finish; a printing with several needs finish given, and a finish "
        "the printing lacks is refused with the finishes it has named. The new copies are "
        "owned and on no deck, binder or box, so search_cards is:unassigned finds them and "
        "set_deck_lines can reserve them. Returns copy_ids and the new copies; get_card "
        "lists them.",
        _object({"printing_id": _STRING, "finish": _STRING,
                 "condition": {**_STRING, "enum": list(CONDITIONS)},
                 "qty": {"type": "integer", "minimum": 1, "maximum": 1000}},
                ("printing_id",)),
        _add_copy),
    ToolSpec(
        "query_help", "Every search_cards term with its aliases, operators and help.",
        _object(), _query_help),
    ToolSpec(
        "collection_summary",
        "How many copies are owned, reserved by decks and free to reserve, how many "
        "decks and deck groups there are, and the collection's total_value (market value, "
        "as get_value gives it).",
        _object(), _collection_summary),
    ToolSpec(
        "get_value",
        "The market value of the whole collection (scope collection), or of one deck, "
        "cube, binder, box or deck group (scope and its id), as its page shows it: total_value "
        "in USD from the preferred price source, in each copy's finish, and copy_count, "
        "the owned and ordered copies it covers (one with no price adds nothing). Never "
        "what was paid.",
        _object({"scope": {**_STRING, "enum": _VALUE_SCOPES}, "id": _ID}, ("scope",)),
        _get_value),
    ToolSpec(
        "get_value_history",
        "The collection's recorded value day by day, owned and ordered copies: parallel "
        "dates, counts, tcg_values and ck_values, and earliest, the first acquisition "
        "date. range limits it to the last that many days; 0 or absent is all of it.",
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
    ToolSpec(
        "list_binders",
        "Every binder by name, as the Binders page lists them: its fields, card_count and "
        "total_value.",
        _object(), _list_binders),
    ToolSpec(
        "get_binder",
        "One binder: its fields, card_count and total_value under binder, and under copies "
        "every copy in it in page and slot order (copies with no position last), each with "
        "copy_id, page, slot, finish, condition and the printing and card data.",
        _object({"id": _ID}, ("id",)), _get_binder),
    ToolSpec(
        "create_binder",
        "Create an empty binder. slots_per_page is how many pockets a page has. Returns "
        "what get_binder returns.",
        _object(_BINDER_PROPERTIES, ("name",)), _create_binder),
    ToolSpec(
        "update_binder",
        "Rename a binder or change its description, color, binder_type, "
        "storage_location or slots_per_page. Partial: an absent key is left unchanged, and "
        "null (or an empty string) clears any text field but name. Its copies are "
        "untouched; slots_per_page cannot go below a slot a copy is in. Returns what "
        "get_binder returns.",
        _object({"id": _ID, **_BINDER_PROPERTIES}, ("id",)),
        _update_binder, _prepare_update_binder),
    ToolSpec(
        "delete_binder",
        "Delete a binder. Its copies stay in the collection, in no binder.",
        _object({"id": _ID}, ("id",)), _delete_binder),
    ToolSpec(
        "set_binder_position",
        "Set the page and slot of one copy in the binder id, or clear both with null. "
        "slot is 1 to the binder's slots_per_page; several copies may share one. A copy "
        "that leaves the binder loses its position. Returns what get_binder returns.",
        _object({"id": _ID, "copy_id": _ID, "page": _POSITION, "slot": _POSITION},
                ("id", "copy_id", "page", "slot")),
        _set_binder_position),
    ToolSpec(
        "add_binder_copies",
        "Put copies into a binder, by copy id (get_card lists them). Each must be in no "
        "binder or box and held by no deck or cube; otherwise the whole call is refused and "
        "nothing changes. To move a copy from another binder use move_binder_copies, and "
        "one from a box move_box_copies with binder_id. "
        "Returns what get_binder returns.",
        _BINDER_COPIES, _add_binder_copies),
    ToolSpec(
        "remove_binder_copies",
        "Take copies out of a binder, by copy id; they stay in the collection. Each must "
        "be in this binder, else the whole call is refused. Returns what get_binder "
        "returns.",
        _BINDER_COPIES, _remove_binder_copies),
    ToolSpec(
        "move_binder_copies",
        "Move copies from the binders they are in to the binder id, in one call. Each must "
        "be in a binder (add_binder_copies takes one that is in no binder or box; "
        "move_box_copies with binder_id takes a boxed one), else the whole call is "
        "refused. Deck and cube membership is unchanged. Returns what get_binder returns "
        "for the target.",
        _BINDER_COPIES, _move_binder_copies),
    ToolSpec(
        "list_decks",
        "Every deck in the collection, or with group only the decks of the group of that "
        "exact name.",
        _object({"group": _STRING}), _list_decks),
    ToolSpec(
        "get_deck",
        "One deck: its lines, the copies each line has reserved, and under cards the full "
        "card object of every line keyed by its printing_id (get_card's card object, without copies), so "
        "the result is a self-contained pack document. On a constructed deck the lines are "
        "its assigned copies, one per printing, finish and zone, with reserved equal to "
        "qty; on any other deck they are its planned cards, with nothing reserved. "
        "lines_digest is the SHA-256 "
        "(lowercase hex) of the lines and their card objects in canonical form: one row "
        "per line, sorted, of printing_id<TAB>qty<TAB>reserved then the card's "
        f"{', '.join(DIGEST_CARD_FIELDS)} as compact JSON, each value as the card "
        "object serves it (colors and color_identity are strings, digested as strings), "
        "absent as null, any array sorted, each row ending in LF (zone is not included, nor prices or images); a client recomputes "
        "it and refuses a file whose lines or cards were altered in copying. A multi-face "
        "card's oracle_text is its faces' texts joined by a line holding //.",
        _DECK_ID, _get_deck),
    ToolSpec(
        "upload_photo",
        "Send one photo of cards to be recognised, as the Upload page does: image is the "
        "file's bytes in base64 and filename its name (.jpg, .jpeg, .png or .webp), which "
        "must not already be stored. set_hint is a set code or name the cards are from. "
        "Returns the photo's id at once; recognition runs in the background, and get_photo "
        "reports it.",
        _object({"filename": _STRING, "image": _STRING, "set_hint": _STRING},
                ("filename", "image")),
        _upload_photo),
    ToolSpec(
        "get_photo",
        "One photo: its status (READY_FOR_OCR or PROCESSING while being recognised, ERROR "
        "with error, READY_FOR_DISAMBIGUATION while a card is undecided, DONE when every "
        "card is decided, INGESTED once in the collection) and its recognised cards. Each "
        "card has card_idx, name, ocr_name, confidence (how sure OCR was of the least "
        "certain text it read, 0 to 1), notes, state (pending, chosen, skipped, filed, or "
        "already_ingested when the same image was filed before), printing_id and finish, "
        "copy_id once filed, and candidates, most likely first.",
        _object({"id": _ID}, ("id",)), _get_photo),
    ToolSpec(
        "list_photos",
        "Photos not yet in the collection, newest first, as the Recent page lists them "
        "(under photos). With disambiguation true, instead every undecided card across "
        "all photos, as the Disambiguate page lists them (under cards: image_id, card_idx, "
        "card_info, candidates).",
        _object({"disambiguation": {"type": "boolean"}}), _list_photos),
    ToolSpec(
        "confirm_photo_cards",
        "Add a recognised photo's cards to the collection. cards records your choice for "
        "any of them first (card_idx, printing_id from its candidates or search_cards, and "
        "finish, by default nonfoil when the printing has it); a card recognition already "
        "chose needs none. The photo is filed once no card is undecided: copy_ids are the "
        "copies added (none while a card is pending, and none for a photo already filed), "
        "and photo is what get_photo returns. A filed card is changed with "
        "correct_photo_card, not here.",
        _object(
            {"id": _ID, "cards": {"type": "array", "items": _object(
                {"card_idx": _CARD_IDX, "printing_id": _STRING, "finish": _STRING},
                ("card_idx", "printing_id"))}},
            ("id",)),
        _confirm_photo_cards),
    ToolSpec(
        "correct_photo_card",
        "Change the printing or finish of one recognised card. Before the photo is filed "
        "this changes what confirm_photo_cards will add; for a filed card it replaces the "
        "copy, and is refused while a deck or cube holds it. Returns what get_photo "
        "returns.",
        _object({"id": _ID, "card_idx": _CARD_IDX, "printing_id": _STRING, "finish": _STRING},
                ("id", "card_idx", "printing_id")),
        _correct_photo_card),
    ToolSpec(
        "skip_photo_card",
        "Leave one recognised card out of the collection. Returns what get_photo returns.",
        _object({"id": _ID, "card_idx": _CARD_IDX}, ("id", "card_idx")),
        _skip_photo_card),
    ToolSpec(
        "delete_photo",
        "Delete a photo and its image. Copies already in the collection stay.",
        _object({"id": _ID}, ("id",)), _delete_photo),
    ToolSpec(
        "reset_photo",
        "Recognise a photo again from the start, as Card detail's Reprocess does. This "
        "DELETES every copy the photo added to the collection. Refused, changing nothing, "
        "while a deck or cube holds one of them. Returns what get_photo returns.",
        _object({"id": _ID}, ("id",)), _reset_photo),
    ToolSpec(
        "refinish_photo",
        "Take a photo's copies out of the collection so their finishes can be chosen again, "
        "as Card detail's Refinish does. This REMOVES every copy the photo added; "
        "recognition is kept, and confirm_photo_cards adds them again. Refused, changing "
        "nothing, for a photo with no filed card, or while a deck or cube holds one of "
        "the copies. Returns what get_photo returns.",
        _object({"id": _ID}, ("id",)), _refinish_photo),
    ToolSpec(
        "detect_corners",
        "Read a photo of card corners (rarity, number and set, bottom left), as Corner "
        "ingest does: image is the file's bytes in base64 and filename its name. Returns "
        "cards, each resolved to a printing_id with foil and condition, skipped readings, "
        "errors, and the image_key to give commit_corners. Nothing is added yet.",
        _object({"filename": _STRING, "image": _STRING}, ("filename", "image")),
        _detect_corners),
    ToolSpec(
        "commit_corners",
        "Add reviewed corner cards to the collection as one batch. image_key is from "
        "detect_corners; each card needs printing_id and may set foil and condition "
        "(detect_corners' card objects can be passed as they are). batch_uuid adds to "
        "that batch, and without one a new batch is made; deck_id puts the copies in a "
        "deck, in deck_zone. Returns added, batch_id and batch_uuid.",
        _object(
            {"image_key": _STRING,
             "cards": {"type": "array", "minItems": 1, "items": {
                 "type": "object", "required": ["printing_id"],
                 "properties": {"printing_id": _STRING, "foil": {"type": "boolean"},
                                "condition": {**_STRING, "enum": list(CONDITIONS)}}}},
             "batch_uuid": _STRING, "deck_id": _ID,
             "deck_zone": {**_STRING, "enum": ZONES}},
            ("image_key", "cards")),
        _commit_corners),
    ToolSpec(
        "create_deck", "Create an empty deck. deck_group names an existing group.",
        _object(
            {"name": _STRING, "format": _STRING, "description": _STRING,
             "deck_group": _STRING},
            ("name",)),
        _create_deck),
    ToolSpec(
        "update_deck",
        "Rename a deck, change its description or format, or move it to another group "
        "(deck_group names an existing group, as in create_deck). Partial: an absent key "
        "is left unchanged, and null (or an empty string) clears description or format, "
        "or takes the deck out of its group. Its lines and reserved copies are "
        "untouched. Returns what get_deck returns.",
        _object(
            {"id": _ID, "name": _STRING, "description": _NULLABLE_STRING,
             "format": _NULLABLE_STRING, "deck_group": _NULLABLE_STRING},
            ("id",)),
        _update_deck, _prepare_update_deck),
    ToolSpec(
        "set_deck_lines",
        "Set which owned copies a deck holds: one per card the lines ask for. Copies the "
        "deck already holds are kept where a line still names them, and the rest are "
        "released. If any line is short the whole call is refused, nothing changes, and "
        "the short lines are named. Any printing of the card in the line's finish may "
        "fill it; the line's own printing is preferred, and a line filled by another "
        "printing comes back from get_deck under the printing that filled it.",
        _object({"id": _ID, "lines": {"type": "array", "items": _LINE}}, ("id", "lines")),
        _set_deck_lines),
    ToolSpec(
        "swap_deck_copy",
        "Exchange one copy a deck holds for another copy of the same card (get_card lists "
        "copy ids), in one call: in_copy_id takes out_copy_id's place, in the same zone. "
        "When another deck held in_copy_id, that deck gets out_copy_id in its place; "
        "otherwise out_copy_id is freed. A copy in a binder or box leaves it. Refused, "
        "changing nothing, when a copy is unknown, the copies are different cards, "
        "out_copy_id is not in the deck, or in_copy_id is not owned or already in the deck. "
        "Returns what get_deck returns; the line comes back under in_copy_id's printing "
        "and finish.",
        _object({"id": _ID, "out_copy_id": _ID, "in_copy_id": _ID},
                ("id", "out_copy_id", "in_copy_id")),
        _swap_deck_copy),
    ToolSpec(
        "add_deck_copies",
        "Put named copies (get_card lists copy ids) in a deck, in zone (default "
        "mainboard). All or nothing: refused when a copy is unknown, held by a cube, "
        "already in a deck, binder or box (move_deck_copies takes it from any of them). "
        "Returns what get_deck returns, without the card objects.",
        _object({"id": _ID, "copy_ids": _COPY_IDS, "zone": _ZONE}, ("id", "copy_ids")),
        _add_deck_copies),
    ToolSpec(
        "remove_deck_copies",
        "Take named copies out of a deck; they stay in the collection. A copy that is not "
        "in this deck is passed over. Returns removed, the number taken out, and the deck "
        "with its lines.",
        _object({"id": _ID, "copy_ids": _COPY_IDS}, ("id", "copy_ids")),
        _remove_deck_copies),
    ToolSpec(
        "move_deck_copies",
        "Move named copies into the deck id, in zone (default mainboard), out of "
        "whatever deck, binder or box holds each. All or nothing: refused when a copy is "
        "unknown or held by a cube. Returns the deck with its lines.",
        _object({"id": _ID, "copy_ids": _COPY_IDS, "zone": _ZONE}, ("id", "copy_ids")),
        _move_deck_copies),
    ToolSpec(
        "release_deck",
        "Return a deck's reserved copies to the collection; the deck stays. Its lines are "
        "then its planned cards, if it has any.",
        _DECK_ID, _release_deck),
    ToolSpec(
        "delete_deck", "Delete a deck. Its copies stay in the collection.",
        _DECK_ID, _delete_deck),
    ToolSpec(
        "validate_deck",
        "Check each line's card is legal in the deck's format, when the card data knows "
        "that format. Deck size and copy limits are not checked.",
        _DECK_ID, _validate_deck),
    ToolSpec(
        "get_cards",
        "Many cards at once: each entry is get_card's card object for that "
        "printing_id, without copies, keyed by the id as given; ids that are not cards are listed under "
        f"missing. At most {MAX_CARD_BATCH} ids per call. Use it instead of get_card "
        "whenever more than a few cards are needed.",
        _object(
            {"ids": {"type": "array", "items": _STRING, "maxItems": MAX_CARD_BATCH}},
            ("ids",)),
        _get_cards, _prepare_get_cards),
    ToolSpec(
        "find_commanders",
        "Autocomplete the caller's owned legendary creatures (and cards that can be a "
        "commander) by part of a name, at most 20, one per card; under two characters "
        "finds none.",
        _object({"q": _STRING}, ("q",)), _find_commanders),
    ToolSpec(
        "browse_commanders",
        "Browse owned commanders with filters. colors is an exact color identity (WUB); "
        "set_before and set_after are years; sort is name (default), cmc, set-date or "
        "colors; limit defaults to 25.",
        _object({
            "colors": _STRING,
            "colors_min": {"type": "integer"},
            "colors_max": {"type": "integer"},
            "cmc_max": {"type": "integer"},
            "set_before": {"type": "integer"},
            "set_after": {"type": "integer"},
            "type": _STRING,
            "text": _STRING,
            "name": _STRING,
            "sort": {**_STRING, "enum": ["name", "cmc", "set-date", "colors"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
        }),
        _browse_commanders),
    ToolSpec(
        "start_commander_deck",
        "Create an idea Commander deck for a commander (oracle_id, see find_commanders), "
        "named after it, with the Command Zone template categories.",
        _object({"commander_oracle_id": _STRING}, ("commander_oracle_id",)),
        _start_commander_deck),
    ToolSpec(
        "get_commander_deck",
        "What narrows a card search for a commander deck: color_identity (the "
        "commander's), held_oracle_ids (the cards the deck holds) and edhrec "
        "(inclusion_rate and synergy_score by oracle_id, when the data exists).",
        _DECK_ID, _get_commander_deck),
    ToolSpec(
        "save_deck_plan",
        "Save a commander deck's plan text and its sub-plan categories (each with name, "
        "target and optionally search_hint). Sub-plans given replace the earlier ones; "
        "the template categories stay.",
        _object({
            "id": _ID,
            "plan": _STRING,
            "sub_plans": {"type": "array", "items": _object(
                {"name": _STRING, "target": {"type": "integer"}, "search_hint": _STRING},
                ("name", "target"))},
        }, ("id",)),
        _save_deck_plan),
    ToolSpec(
        "add_commander_card",
        "Put one copy (copy_id from get_card) in a commander deck and file it under "
        "categories, template roles or sub-plan names. Refused for a second copy of a "
        "card (basic lands exempt), a card outside the commander's color identity, a "
        "copy already placed, or an unknown category. Returns the card's roles, the "
        "deck's card count and its audit.",
        _object({"id": _ID, "collection_id": _ID, "categories": _STRING_LIST},
                ("id", "collection_id", "categories")),
        _add_commander_card),
    ToolSpec(
        "add_basic_lands",
        "Fill a deck with owned basic lands that no deck or cube holds, full art first, "
        "under the Lands category. Returns how many of each were added.",
        _object({"id": _ID, **{name: _BASIC_COUNT for name in
                               ("plains", "island", "swamp", "mountain", "forest")}},
                ("id",)),
        _add_basic_lands),
    ToolSpec(
        "bling_deck",
        "Swap each card in a deck for the blingiest free owned printing of the same "
        "card (borderless, full art, showcase, extended art, serialized, foil, promo). "
        "dry_run lists the swaps without making them.",
        _object({"id": _ID, "dry_run": {"type": "boolean"}}, ("id",)), _bling_deck),
    ToolSpec(
        "analyze_mana",
        "A commander deck's colored pip counts and weights, mana curve, warnings, "
        "recommended land count and basic land split.",
        _DECK_ID, _analyze_mana),
    ToolSpec(
        "find_cards_by_name",
        "Card rules by name: the card called name (oracle or printing name), else every "
        "card whose name contains it, owned or not, each with a preferred printing.",
        _object({"name": _STRING}, ("name",)), _find_cards_by_name),
    ToolSpec(
        "find_jumpstart_cards",
        "One row per card matching a Jumpstart slot: mana value, color (exactly one), "
        "rarity of the printing, card type, and a theme word matched in rules text, type "
        "line or name. owned keeps to the collection. limit defaults to 50.",
        _object({
            "cmc": {"type": "number"},
            "mv_min": {"type": "number"},
            "mv_max": {"type": "number"},
            "color": _STRING,
            "rarity": _STRING,
            "type": _STRING,
            "theme": _STRING,
            "owned": {"type": "boolean"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
        }),
        _find_jumpstart_cards),
    ToolSpec(
        "find_printings_by_name",
        "Each card name's set_code and collector_number, an owned printing first; names "
        "that match no card are left out.",
        _object({"names": _STRING_LIST}, ("names",)), _find_printings_by_name),
    ToolSpec(
        "insert_jumpstart_deck",
        "Create an idea Jumpstart deck named '<theme> (Jumpstart)' planning the named "
        "cards, one Thriving land and basics for color (W, U, B, R, G, C for no lands, "
        "or a pair such as WU). A Thriving land the collection lacks is added to it. "
        "Refused when the deck name is taken or a card has no printing.",
        _object({
            "color": _STRING,
            "theme": _STRING,
            "description": _STRING,
            "cards": _STRING_LIST,
            "basics": {"type": "integer", "minimum": 0, "maximum": 1000},
        }, ("color", "theme", "cards")),
        _insert_jumpstart_deck),
    ToolSpec(
        "remove_planned_cards",
        "Drop printings from an idea deck's planned cards (get_deck lists them). Held "
        "copies are untouched. Returns removed, the number of planned lines dropped, "
        "and what get_deck returns without the card objects.",
        _object({"id": _ID, "printing_ids": _STRING_LIST}, ("id", "printing_ids")),
        _remove_planned_cards),
    ToolSpec(
        "list_groups",
        "The user's deck groups (a cube, a set of packs), each with its description, "
        "format label, deck count and the cards its decks hold. A deck belongs to at most "
        "one group; list_decks takes the group's name to list its decks.",
        _object(), _list_groups),
    ToolSpec(
        "get_group", "One deck group and its decks, by id or exact name.",
        _object({"id": _ID, "name": {**_STRING, "description": "Exact group name, instead of id"}}),
        _get_group),
    ToolSpec(
        "create_group",
        "Create a deck group. Names are unique. create_deck's deck_group then takes its "
        "name.",
        _object(
            {"name": _STRING, "description": _STRING,
             "format": {**_STRING, "description": "Free-text format label"}},
            ("name",)),
        _create_group),
    ToolSpec(
        "update_group",
        "Rename a deck group or change its description or format label; a rename moves "
        "its decks with it. Partial: an absent key is left unchanged, and null (or an "
        "empty string) clears description or format.",
        _object(
            {"id": _ID, "name": _STRING, "description": _NULLABLE_STRING,
             "format": _NULLABLE_STRING},
            ("id",)),
        _update_group, _prepare_update_group),
    ToolSpec(
        "delete_group",
        'Delete a deck group. decks chooses what happens to its decks: "ungroup" keeps '
        'them without a group, "delete" deletes them with it (their cards return to the '
        "collection).",
        _object(
            {"id": _ID, "decks": {**_STRING, "enum": list(_GROUP_DELETE_MODES)}},
            ("id", "decks")),
        _delete_group, _prepare_delete_group),
    ToolSpec(
        "list_cubes",
        "The user's cubes, each with its description, storage_location, source rule (null unless its list "
        "was generated by build_cube_list), number of lines and number of cards. A cube "
        "holds copies only through hold_cube_copies.",
        _object(), _list_cubes),
    ToolSpec(
        "get_cube",
        "One cube: its description, storage_location, source rule, its lines (card oracle_id and name, qty, "
        "preferred printing_id or null; and per line where the copies that could fill it "
        "stand, any printing filling it: held, held_on_order, on_order, free and elsewhere "
        "(copy lists; held_on_order is ordered copies the cube or its packs hold, on_order "
        "ordered copies nothing holds; elsewhere has each copy's holder deck, cube, binder "
        "or box) and counts {held, held_on_order, on_order, free, elsewhere, short, to_buy}), "
        "not_on_list (held copies filling no line: cards "
        "off the list and copies past a line's qty), buy_list (lines with to_buy > 0 "
        "with qty to buy and preferred printing_id or null), its packs (deck id, name, card count), the copies it "
        "holds (copy_id, printing_id, finish, the list line it fills or null, and pack_id: "
        "the pack deck holding it, null for a copy the cube holds directly; a pack's "
        "copies are included) and its change log (one entry per line added, cut "
        "or changed, with time and before and after).",
        _DECK_ID, _get_cube),
    ToolSpec(
        "create_cube", "Create a cube with an empty list. Names are unique.",
        _object({"name": _STRING, "description": _STRING, "storage_location": _STRING},
                ("name",)), _create_cube),
    ToolSpec(
        "update_cube",
        "Rename a cube or change its description or storage_location (where it is "
        "kept, free text). Partial: an absent key is left unchanged, and null (or an "
        "empty string) clears the description or storage_location. The list is "
        "untouched. Returns what get_cube returns.",
        _object({"id": _ID, "name": _STRING, "description": _NULLABLE_STRING,
                 "storage_location": _NULLABLE_STRING}, ("id",)),
        _update_cube, _prepare_update_cube),
    ToolSpec(
        "delete_cube",
        "Delete a cube with its list and change log, releasing the copies it holds. packs "
        'chooses what happens to its packs: "detach" keeps the decks as standalone decks '
        'with their copies, "delete" deletes them and frees their copies.',
        _object({"id": _ID, "packs": {**_STRING, "enum": list(CUBE_PACK_MODES)}},
                ("id", "packs")),
        _delete_cube, _prepare_delete_cube),
    ToolSpec(
        "add_cube_packs",
        "Make existing decks packs of a cube, by deck id. A deck is a pack of at most one "
        "cube: if any deck is already a pack of another cube, or does not exist, the whole "
        "call is refused and nothing changes. A deck in a deck group can be a pack too. "
        "The copies a pack holds count as held by the cube. Returns what get_cube returns.",
        _object({"id": _ID, "deck_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "deck_ids")),
        _add_cube_packs),
    ToolSpec(
        "remove_cube_packs",
        "Take decks out of a cube's packs, by deck id; each must be a pack of this cube, "
        "else the whole call is refused. The decks stay, with their copies. Returns what "
        "get_cube returns.",
        _object({"id": _ID, "deck_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "deck_ids")),
        _remove_cube_packs),
    ToolSpec(
        "list_wishlist",
        "The cards the user wants, as the Collection page's wishlist panel lists them, "
        "highest priority then newest first: id, oracle_id, name, type_line, mana_cost, "
        "printing_id, set_code, collector_number and image_uri (null when any printing "
        "will do), max_price, priority, notes, added_at, source and fulfilled_at. The "
        "panel shows only unfulfilled entries (fulfilled false); without fulfilled both "
        "are listed. name matches part of a card name.",
        _object({"fulfilled": {"type": "boolean"}, "name": _STRING,
                 "limit": {"type": "integer", "minimum": 1, "maximum": _SQLITE_INT_MAX}}),
        _list_wishlist),
    ToolSpec(
        "get_wishlist_entry", "One wishlist entry, with the fields list_wishlist gives.",
        _object({"id": _ID}, ("id",)), _get_wishlist_entry),
    ToolSpec(
        "add_wishlist",
        "Want one or several cards. Each entry names a card (name, or a double-faced "
        "card's front face). set_code, with collector_number if needed, asks for one "
        "printing; without them any printing will do. priority (default 0) sorts higher "
        "first. A card or printing that is not found refuses the whole call and nothing "
        "is added. Returns entries, the new ones.",
        _object({"entries": {"type": "array", "minItems": 1, "maxItems": MAX_CARD_BATCH,
                             "items": _object(
                                 {
                                     "name": _STRING,
                                     "set_code": _STRING,
                                     "collector_number": _STRING,
                                     "max_price": _NULLABLE_NUMBER,
                                     "priority": {"type": "integer"},
                                     "notes": _NULLABLE_STRING,
                                 },
                                 ("name",),
                             )}},
                ("entries",)),
        _add_wishlist),
    ToolSpec(
        "update_wishlist_entry",
        "Correct a wishlist entry. Partial: an absent key is left unchanged. printing_id "
        "must be a printing of the same card, and null asks for any printing; null (or "
        "an empty string for notes) clears max_price or notes. To want another card, "
        "delete the entry and add one.",
        _object({"id": _ID, "printing_id": _NULLABLE_STRING,
                 "max_price": _NULLABLE_NUMBER, "priority": {"type": "integer"},
                 "notes": _NULLABLE_STRING}, ("id",)),
        _update_wishlist_entry, _prepare_update_wishlist_entry),
    ToolSpec(
        "fulfill_wishlist_entry",
        "Mark a wishlist entry as got: it leaves the wishlist panel and stays listed with "
        "fulfilled_at. add_copy does this by itself for a matching entry.",
        _object({"id": _ID}, ("id",)), _fulfill_wishlist_entry),
    ToolSpec(
        "delete_wishlist_entry", "Delete a wishlist entry for good.",
        _object({"id": _ID}, ("id",)), _delete_wishlist_entry),
    ToolSpec(
        "set_cube_list",
        "Replace a cube's whole list. Each line is a card (oracle_id), a qty of at least 1 "
        "and optionally the preferred printing_id, which must be a printing of that card. "
        "One line per card. All or nothing: any bad line refuses the call and changes "
        "nothing. The cube's source rule, if any, is kept. Returns what get_cube returns.",
        _object({"id": _ID, "lines": {"type": "array", "items": _CUBE_LINE}}, ("id", "lines")),
        _set_cube_list),
    ToolSpec(
        "set_cube_line",
        "Set one card's line: qty and preferred printing_id (absent or null: no "
        "preference). Adds the line when the card is not on the list; qty 0 cuts it. "
        "Returns what get_cube returns.",
        _object({"id": _ID, "oracle_id": _STRING,
                 "qty": {"type": "integer", "minimum": 0, "maximum": 1000},
                 "printing_id": _NULLABLE_STRING}, ("id", "oracle_id", "qty")),
        _set_cube_line),
    ToolSpec(
        "build_cube_list",
        "Generate a cube's list once from a set rule, replacing the list and keeping the "
        "rule as the cube's source: one line per card with a printing in set_code, at the "
        "qty of its rarity (0 leaves a rarity out), preferring its printing in that set. "
        "no_basics leaves out basic lands. After that the list is edited like any other.",
        _object({"id": _ID, "set_code": _STRING, "no_basics": {"type": "boolean"},
                 "qty": _object({r: {"type": "integer", "minimum": 0, "maximum": 1000}
                                 for r in ("common", "uncommon", "rare", "mythic")},
                                ("common", "uncommon", "rare", "mythic"))},
                ("id", "set_code", "no_basics", "qty")),
        _build_cube_list),
    ToolSpec(
        "hold_cube_copies",
        "Take copies for a cube, by copy id. Each must be owned or ordered, in no binder or "
        "box and held by no deck or cube; otherwise the whole call is refused, naming each copy "
        "and why, and nothing changes. A held copy is reserved: no deck can take it. "
        "Editing the cube's list never moves a copy. Receiving an ordered copy keeps it in the "
        "cube. Returns what get_cube returns.",
        _object({"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "copy_ids")),
        _hold_cube_copies),
    ToolSpec(
        "release_cube_copies",
        "Give copies back from a cube, by copy id. Each must be held by this cube, else "
        "the whole call is refused and nothing changes. Returns what get_cube returns.",
        _object({"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "copy_ids")),
        _release_cube_copies),
    ToolSpec(
        "list_boxes",
        "The user's boxes, each with its description, card_count and total_value. A copy "
        "is in at most one binder or box.",
        _object(), _list_boxes),
    ToolSpec(
        "get_box",
        "One box and the copies in it, each with copy_id, "
        f"{', '.join(_BOX_COPY_FIELDS)}.",
        _DECK_ID, _get_box),
    ToolSpec(
        "create_box", "Create an empty box. Returns what get_box returns.",
        _object({"name": _STRING, "description": _STRING}, ("name",)), _create_box),
    ToolSpec(
        "update_box",
        "Rename a box or change its description. Partial: an absent key is left "
        "unchanged, and null (or an empty string) clears the description. A box keeps a "
        "name. Returns what get_box returns.",
        _object({"id": _ID, "name": _STRING, "description": _NULLABLE_STRING}, ("id",)),
        _update_box, _prepare_update_box),
    ToolSpec(
        "delete_box", "Delete a box. Its copies stay in the collection, in no box.",
        _DECK_ID, _delete_box),
    ToolSpec(
        "add_box_copies",
        "Put copies in a box, by copy id (get_card lists them). Each must be in no deck, "
        "cube, binder or box; otherwise the whole call is refused and nothing changes "
        "(move_box_copies takes a copy from where it is). Returns what get_box returns.",
        _object({"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "copy_ids")),
        _add_box_copies),
    ToolSpec(
        "remove_box_copies",
        "Take copies out of a box, by copy id; they stay in the collection. Each must be "
        "in this box, else the whole call is refused. Returns what get_box returns.",
        _object({"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id", "copy_ids")),
        _remove_box_copies),
    ToolSpec(
        "move_box_copies",
        "Move copies, by copy id, into a box or a binder (give exactly one of box_id and "
        "binder_id), out of whatever deck, binder or box they are in. A copy a cube holds "
        "refuses the whole call. Returns moved, the number of copies, and the target.",
        _object({"copy_ids": {"type": "array", "items": _ID, "minItems": 1},
                 "box_id": _ID, "binder_id": _ID}, ("copy_ids",)),
        _move_box_copies),
    ToolSpec(
        "list_orders",
        "Every order, newest first, as the Orders page lists them: its fields, card_count "
        "and ordered_count (how many of its copies have not arrived).",
        _object(), _list_orders),
    ToolSpec(
        "get_order",
        "One order: its fields under order, and under copies every copy on it, each with "
        f"copy_id, {', '.join(_ORDER_COPY_FIELDS)}.",
        _object({"id": _ID}, ("id",)), _get_order),
    ToolSpec(
        "create_order",
        "Record an order and its copies, which are ordered until receive_order. "
        f"{_ORDER_LINES_HELP} {_ORDER_CUBE_HELP} An order_number already recorded for the "
        "same seller_name is refused. Returns what get_order returns.",
        _object({**_ORDER_PROPERTIES, "lines": _ORDER_LINES, "cube_id": _ID}, ("lines",)),
        _create_order),
    ToolSpec(
        "update_order",
        "Change an order's fields. Partial: an absent key is left unchanged, and null (or "
        "an empty string, for a text field) clears it. The copies are untouched. Returns "
        "what get_order returns.",
        _object({"id": _ID, **_ORDER_PROPERTIES}, ("id",)),
        _update_order, _prepare_update_order),
    ToolSpec(
        "add_order_copies",
        f"Add copies to an order. {_ORDER_LINES_HELP} {_ORDER_CUBE_HELP} Returns what "
        "get_order returns.",
        _object({"id": _ID, "lines": _ORDER_LINES, "cube_id": _ID}, ("id", "lines")),
        _add_order_copies),
    ToolSpec(
        "receive_order",
        "Mark an order's ordered copies as arrived: they become owned. Without copy_ids, "
        "all of them; with copy_ids, only those (an id that is not an ordered copy of "
        "this order is passed over). Returns received, the number that changed, and what "
        "get_order returns.",
        _object({"id": _ID, "copy_ids": {"type": "array", "items": _ID, "minItems": 1}},
                ("id",)),
        _receive_order),
    ToolSpec(
        "delete_order",
        "Delete an order. Refused, naming the count, while any of its copies is still "
        "ordered: receive_order or delete_copy them first. Copies that have arrived stay "
        "in the collection, no longer under an order.",
        _object({"id": _ID}, ("id",)), _delete_order),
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
        f"prices and the caller's owned copies). {_BOOSTER_HELP}",
        _object(_BOOSTER_PROPERTIES, ("set_code", "product")),
        _get_booster_sheets),
    ToolSpec(
        "search_sealed_products",
        "Sealed products (boxes, bundles, decks) in the catalogue, by words of the name (q) "
        "or else by set_code; one of the two is needed. category narrows either. Each has "
        "uuid, which add_sealed and open_sealed take, and has_contents.",
        _object({"q": _STRING, "set_code": _STRING, "category": _STRING,
                 "limit": {"type": "integer", "minimum": 1, "maximum": 500}}),
        _search_sealed_products),
    ToolSpec(
        "get_sealed_product",
        "One catalogue product by uuid, and under contents what opening it gives: cards, "
        "sealed_sub_products, other_items, and openable (false when no card is known). A "
        "Jumpstart product also has jumpstart_themes: each theme's variations, whose name "
        "open_sealed takes as deck_name.",
        _object({"uuid": _STRING}, ("uuid",)), _get_sealed_product),
    ToolSpec(
        "list_sealed",
        "The caller's sealed entries, newest first, with product details and latest prices. "
        "totals counts owned and listed entries (entries, quantity, cost, market value, "
        "gain_loss, and every status under by_status) and ignores the filters.",
        _object({"set_code": _STRING, "category": _STRING, "subtype": _STRING,
                 "status": _STRING}),
        _list_sealed),
    ToolSpec(
        "get_sealed", "One sealed entry by id, as list_sealed lists it.",
        _object({"id": _ID}, ("id",)), _get_sealed),
    ToolSpec(
        "add_sealed",
        "Add a catalogue product (sealed_product_uuid) to the caller's sealed collection, "
        "owned. quantity defaults to 1 and condition to Near Mint; purchase_price is per "
        "unit. Returns what get_sealed returns.",
        _object({"sealed_product_uuid": _STRING, **_SEALED_PURCHASE}, ("sealed_product_uuid",)),
        _add_sealed),
    ToolSpec(
        "update_sealed",
        "Change a sealed entry's fields. Partial: an absent key is left unchanged, and null "
        "clears purchase_price, purchase_date, source, seller_name or notes (an empty string "
        "too, for the text ones); quantity and condition cannot be cleared. Status changes "
        "only by dispose_sealed. Returns what get_sealed returns.",
        _object({"id": _ID, **_SEALED_PURCHASE}, ("id",)),
        _update_sealed, _prepare_update_sealed),
    ToolSpec(
        "dispose_sealed",
        f"Move sealed entries to a status. The moves allowed are: {_SEALED_STATUS_RULE}. "
        "With one id, a move not allowed is refused, and quantity below the entry's splits "
        "that many off into a new entry. With several, the entries that cannot move are "
        "passed over. Returns disposed and skipped ids.",
        _object({"ids": {"type": "array", "items": _ID, "minItems": 1},
                 "status": {**_STRING, "enum": _SEALED_STATUSES},
                 "sale_price": {"type": "number"}, "quantity": _SEALED_QUANTITY},
                ("ids", "status")),
        _dispose_sealed),
    ToolSpec(
        "delete_sealed",
        "Delete a sealed entry for good. To record that it was sold, traded or the like, use "
        "dispose_sealed. Cards from opening it stay.",
        _object({"id": _ID}, ("id",)), _delete_sealed),
    ToolSpec(
        "open_sealed",
        "Open one unit of a product: its known cards join the collection as owned copies and "
        "its sealed sub-products join the sealed collection. sealed_collection_id names the "
        "owned entry that is opened; without it, an owned entry of the product is used if "
        "there is one, and otherwise none is recorded unless track_in_sealed is true (then "
        "with purchase_price and purchase_date). condition is the cards', default Near Mint. "
        "Returns batch_id, cards_added, sealed_added and errors. A Jumpstart booster is "
        "opened by theme instead: give deck_name (from get_sealed_product) and "
        "sealed_collection_id; every card of the theme is added or none, and batch_id, "
        "cards_added, theme and variation are returned.",
        _object({"sealed_product_uuid": _STRING, "sealed_collection_id": _ID,
                 "condition": _SEALED_CONDITION, "track_in_sealed": {"type": "boolean"},
                 "purchase_price": {"type": "number"}, "purchase_date": _STRING,
                 "deck_name": _STRING},
                ("sealed_product_uuid",)),
        _open_sealed),
)

# --- imports and their batches (the steps: mtg_collector/mcp_imports.py) -------


def _ingesting(step: Callable[..., dict]) -> Callable[[_Tenant, dict], dict]:
    """A handler running step in one transaction; its refusals are the tool's."""
    def handler(tenant: _Tenant, args: dict) -> dict:
        with tenant.transaction() as conn:
            try:
                return step(conn, args)
            except IngestError as e:
                raise Refusal(str(e)) from None
    return handler


def _prepare_update_batch(args: dict) -> dict:
    return _refuse_unknown_keys(
        args, "update_batch", ("id", "name", "product_type", "set_code", "notes"))


def _update_batch(tenant: _Tenant, args: dict) -> dict:
    return _ingesting(update_batch)(tenant, {"id": args["id"], **_patch(args)})


_CORRECTION = {"index": {"type": "integer", "minimum": 0}, "printing_id": _NULLABLE_STRING}
_CORRECTIONS = {"type": "array", "items": _object(_CORRECTION, ("index", "printing_id"))}

_COMMIT_PROPERTIES = {
    "commit": {"type": "boolean", "default": False},
    "deck_id": _ID,
    "binder_id": _ID,
}

_BATCH_PROPERTIES = {
    **_COMMIT_PROPERTIES,
    "batch_name": _STRING,
    "product_type": _STRING,
    "batch_set_code": _STRING,
}

_IMPORT_HELP = (
    "Without commit: true nothing is stored: each line comes back with what it resolved "
    "to, resolved and error, so it can be checked. To correct, edit the input or pass "
    "corrections, each naming a line's index and the printing_id it should be, or null "
    "to leave it out; then call again with commit: true. Lines that resolve to nothing "
    "are not added. deck_id or binder_id (not both) puts the new copies there."
)

_BATCH_IMPORT_HELP = (
    "A commit files the copies in one batch (batch_name, default dated; see "
    "list_batches) and reports it under committed.batch_id."
)

TOOLS += (
    ToolSpec(
        "import_list",
        "Import a CSV export of another collection site (moxfield, archidekt, deckbox) or a "
        "text deck list (decklist: '<qty> <name> (<SET>) <number> [*F*]'), as the CSV "
        "import page does; format defaults to auto-detect. "
        f"{_IMPORT_HELP} {_BATCH_IMPORT_HELP}",
        _object({"text": _STRING,
                 "format": {**_STRING, "enum": list(CSV_FORMATS)},
                 "corrections": _CORRECTIONS, **_BATCH_PROPERTIES}, ("text",)),
        _ingesting(import_list)),
    ToolSpec(
        "import_order",
        "Import a seller's order text (TCGPlayer or Card Kingdom, HTML or plain text), as "
        "the Order ingest page does; format defaults to auto-detect. Without commit: true "
        "nothing is stored: each order comes back with its index (order), import_state (new, "
        "unchanged or changed against the stored order of the same number and seller, with "
        "differences) and items, each with its index, what it resolved to and error. To "
        "correct, edit the text, pass corrections (order, index, and the printing_id the "
        "line should be, or null to leave it out) or skip_orders, then call again with "
        "commit: true. A commit creates each new order with its copies, ordered unless "
        "status says owned, in the order's batch; an order already stored gains only the "
        "copies it lacks. committed.order_ids names the orders that gained copies. "
        "deck_id or binder_id (not both) puts the new copies there.",
        _object({"text": _STRING,
                 "format": {**_STRING, "enum": list(ORDER_FORMATS)},
                 "corrections": {"type": "array", "items": _object(
                     {"order": {"type": "integer", "minimum": 0}, **_CORRECTION},
                     ("order", "index", "printing_id"))},
                 "skip_orders": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                 "status": {**_STRING, "enum": ["ordered", "owned"]},
                 **_COMMIT_PROPERTIES}, ("text",)),
        _ingesting(import_order)),
    ToolSpec(
        "import_ids",
        "Add cards typed by set code and collector number, as the Manual ID page does. Each "
        "line may say foil, and the printed rarity letter (C, U, R, M, P, L, T), which "
        "looks promos (P) and tokens (T) up in their own sets. condition applies to every "
        f"line and defaults to Near Mint. {_IMPORT_HELP} {_BATCH_IMPORT_HELP}",
        _object({"lines": {"type": "array", "minItems": 1, "items": _object(
                     {"set_code": {**_STRING, "minLength": 1},
                      "collector_number": {**_STRING, "minLength": 1},
                      "foil": {"type": "boolean"}, "rarity": _STRING},
                     ("set_code", "collector_number"))},
                 "condition": {**_STRING, "enum": list(CONDITIONS)},
                 "corrections": _CORRECTIONS, **_BATCH_PROPERTIES}, ("lines",)),
        _ingesting(import_ids)),
    ToolSpec(
        "list_batches",
        "The import batches, newest first, as the Batches page lists them: id, name, "
        "batch_type, card_count, deck and the rest. Order batches appear only with "
        "type: order.",
        _object({"type": _STRING}), _ingesting(list_batches)),
    ToolSpec(
        "get_batch",
        "One batch and its cards, each with copy_id, printing_id, name, set_code, "
        "collector_number, finish, condition, status, and the deck, cube, binder or box "
        "holding it.",
        _object({"id": _ID}, ("id",)), _ingesting(get_batch)),
    ToolSpec(
        "update_batch",
        "Rename a batch or change its product_type, set_code or notes. Partial: an absent "
        "key is left unchanged, and null (or an empty string) clears it (a name cannot be "
        "cleared). Returns what get_batch returns.",
        _object({"id": _ID, "name": _NULLABLE_STRING, "product_type": _NULLABLE_STRING,
                 "set_code": _NULLABLE_STRING, "notes": _NULLABLE_STRING}, ("id",)),
        _update_batch, _prepare_update_batch),
    ToolSpec(
        "assign_batch_to_deck",
        "Put all of a batch's cards on a deck, in zone (default mainboard). Refused, "
        "changing nothing, when any of them is already on a deck, cube, binder or box. Returns "
        "assigned and what get_batch returns.",
        _object({"id": _ID, "deck_id": _ID,
                 "zone": {**_STRING, "enum": ZONES, "default": "mainboard"}},
                ("id", "deck_id")),
        _ingesting(assign_batch_to_deck)),
    ToolSpec(
        "delete_batch",
        "Undo an import: delete the batch and the copies it added. Refused, naming them, "
        "once any has moved (no longer owned, or on a deck, cube, binder or box; release_deck "
        "or remove_box_copies first). An order's batch holds no import to undo: delete_copy its copies, then "
        "delete_order, and delete_batch then removes the emptied batch.",
        _object({"id": _ID}, ("id",)), _ingesting(delete_batch)),
)

_BY_NAME = {tool.name: tool for tool in TOOLS}
_VALIDATORS = {tool.name: Draft202012Validator(tool.input_schema) for tool in TOOLS}
_EXTRA_CHECKS: dict[str, Callable[[dict], str | None]] = {
    "get_card": _check_get_card, "get_value": _check_get_value}


def _check_arguments(name: str, arguments: dict) -> None:
    error = next(_VALIDATORS[name].iter_errors(arguments), None)
    if error is not None:
        raise MCPError(INVALID_PARAMS, f"invalid arguments for {name}: {error.message}")
    check = _EXTRA_CHECKS.get(name)
    problem = None if check is None else check(arguments)
    if problem is not None:
        raise MCPError(INVALID_PARAMS, f"invalid arguments for {name}: {problem}")


def _result(value: Any) -> CallToolResult:
    text = json.dumps(value)
    # Re-read, so a service's integer keys are the strings a client sees either way.
    return CallToolResult(
        content=[TextContent(type="text", text=text)], structured_content=json.loads(text))


def build_server(db_path: str, generator: PackGenerator | None) -> Server:
    tenant = _Tenant(db_path, generator)

    async def list_tools(ctx, params) -> ListToolsResult:
        return ListToolsResult(tools=[
            McpTool(name=t.name, description=t.description, input_schema=t.input_schema)
            for t in TOOLS
        ])

    async def call_tool(ctx, params) -> CallToolResult:
        tool = _BY_NAME.get(params.name)
        if tool is None:
            raise MCPError(INVALID_PARAMS, f"unknown tool {params.name!r}")
        try:
            arguments = tool.prepare(params.arguments or {})
            _check_arguments(tool.name, arguments)
            # The worker thread gets a copy of the context, tenant binding included.
            value = await anyio.to_thread.run_sync(tool.handler, tenant, arguments)
        except Refusal as refusal:
            return CallToolResult(
                content=[TextContent(type="text", text=str(refusal))], is_error=True)
        return _result(value)

    return Server(SERVER_NAME, on_list_tools=list_tools, on_call_tool=call_tool)


class McpEndpoint:
    """The ASGI app mounted at ``/mcp``: stateless, one plain JSON reply per POST.

    A session manager serves only the event loop it runs on and runs once, and
    each listener has its own loop and lifespan, so ``run`` makes one per lifespan.
    """

    def __init__(self, db_path: str, generator: PackGenerator | None):
        self._server = build_server(db_path, generator)
        self._apps: dict[asyncio.AbstractEventLoop, StreamableHTTPASGIApp] = {}

    @contextlib.asynccontextmanager
    async def run(self):
        manager = StreamableHTTPSessionManager(
            self._server, json_response=True, stateless=True,
            max_request_body_size=MAX_REQUEST_BYTES)
        loop = asyncio.get_running_loop()
        async with manager.run():
            self._apps[loop] = StreamableHTTPASGIApp(manager)
            try:
                yield
            finally:
                del self._apps[loop]

    async def __call__(self, scope, receive, send):
        if scope["method"] == "GET":
            # With no sessions there is nothing to push: the SDK would hold an
            # event stream open that never carries anything.
            await Response(status_code=405, headers={"Allow": "POST"})(scope, receive, send)
            return
        await self._apps[asyncio.get_running_loop()](scope, receive, send)
