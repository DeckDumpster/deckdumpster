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
import contextlib
import json
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass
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

from mtg_collector.db.card_rules import card_rules
from mtg_collector.db.models import (
    CUBE_PACK_MODES,
    DECK_STATE_CONSTRUCTED,
    BatchRepository,
    BinderRepository,
    CollectionEntry,
    CollectionRepository,
    CubeRepository,
    DeckGroupRepository,
    DeckRepository,
    Order,
    OrderRepository,
    PrintingRepository,
    SetRepository,
)
from mtg_collector.importers import IMPORTERS
from mtg_collector.mcp_digest import DIGEST_CARD_FIELDS, lines_digest
from mtg_collector.search.keywords import STATUS_ORDER, load_keywords
from mtg_collector.services import ingest
from mtg_collector.tenancy.connection import tenant_connection, tenant_db_path
from mtg_collector.utils import CONDITIONS, now_iso

SERVER_NAME = "deckdumpster"
ZONES = ["mainboard", "sideboard", "commander"]
MAX_CARD_BATCH = 500
#: The tool's ``decks`` values, and the repository's name for each.
_GROUP_DELETE_MODES = {"ungroup": "ungroup", "delete": "delete_decks"}
_SQLITE_INT_MAX = 2**63 - 1
_ORDER_COPY_FIELDS = (
    "printing_id", "name", "set_code", "set_name", "collector_number", "rarity",
    "image_uri", "finish", "condition", "status", "purchase_price", "acquired_at",
)
_ORDER_FORMATS = ("auto", "tcg_html", "tcg_text", "ck_html", "ck_text")
_SKIPPED = "left out by a correction"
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

    def __init__(self, db_path: str):
        self.db_path = db_path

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
        "deck_id, deck_name, deck_zone, binder_id and binder_name appear only when they "
        "hold for every copy in the row, so a row without them may still hold placed "
        "copies: is:unassigned counts the free ones (held by no deck or cube, in no binder), and get_card lists each copy's deck and cube.",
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
        return {"copy": next(c for c in repo.copies_of(entry.printing_id)
                             if c["copy_id"] == copy_id)}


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
    """The finish a new copy of a printing gets: the one asked for, or its only one."""
    printing = PrintingRepository(conn).get(printing_id)
    if printing is None:
        raise Refusal(f"unknown printing_id {printing_id!r}")
    finishes = printing.finishes
    if finish is None:
        if len(finishes) != 1:
            raise Refusal(
                f"printing {printing_id!r} offers several finishes; say which with finish: "
                f"{finishes}")
        return finishes[0]
    if finish not in finishes:
        raise Refusal(
            f"finish {finish!r} is not offered by printing {printing_id!r}; "
            f"available: {finishes}")
    return finish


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
        }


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


def _validate_deck(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        result = DeckRepository(conn).validate(int(args["id"]))
    if result is None:
        raise Refusal("deck not found")
    return result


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
    return _refuse_unknown_keys(args, "update_cube", ("id", "name", "description"))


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


def _add_lines(conn, order_id: int, lines: list[dict]) -> None:
    repo = OrderRepository(conn)
    for line in lines:
        finish = _offered_finish(conn, line["printing_id"], line.get("finish"))
        for _ in range(int(line.get("qty", 1))):
            repo.add_card(
                order_id, line["printing_id"], finish,
                line.get("condition", "Near Mint"), line.get("price"))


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
        _add_lines(conn, order_id, args["lines"])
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
        _add_lines(conn, order_id, args["lines"])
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


def _printing_fields(conn, printing_id: str) -> dict:
    """What a corrected line shows for the printing the caller chose."""
    from mtg_collector.cli.crack_pack_server import card_detail

    printing = PrintingRepository(conn).get(printing_id)
    if printing is None:
        raise Refusal(f"unknown printing_id {printing_id!r}")
    return {
        "printing_id": printing_id,
        "name": card_detail(conn, printing_id)["name"],
        "set_code": printing.set_code,
        "set_name": SetRepository(conn).get(printing.set_code).set_name,
        "collector_number": printing.collector_number,
        "image_uri": printing.image_uri or "",
    }


def _correct_lines(conn, lines: list[dict], corrections: list[dict], name_key: str) -> None:
    """Apply each {index, printing_id}: another printing for the line, or none."""
    for correction in corrections:
        index, printing_id = int(correction["index"]), correction["printing_id"]
        if not 0 <= index < len(lines):
            raise Refusal(f"no line {index}; the list has {len(lines)}")
        line = lines[index]
        if printing_id is None:
            line.update(printing_id=None, resolved=False, error=_SKIPPED)
            continue
        fields = _printing_fields(conn, printing_id)
        fields[name_key] = fields.pop("name")
        line.update(fields, resolved=True, error=None)


def _commit_target(conn, args: dict) -> dict:
    """The page's assign_target and batch fields, from the tool's arguments."""
    if "deck_id" in args and "binder_id" in args:
        raise Refusal("give deck_id or binder_id, not both")
    data = {k: args[k] for k in ("product_type", "batch_set_code") if k in args}
    if "deck_id" in args:
        _require_deck(DeckRepository(conn), int(args["deck_id"]))
        data["assign_target"] = f"deck:{int(args['deck_id'])}"
    if "binder_id" in args:
        if BinderRepository(conn).get(int(args["binder_id"])) is None:
            raise Refusal("binder not found")
        data["assign_target"] = f"binder:{int(args['binder_id'])}"
    return data


@contextlib.contextmanager
def _ingest_transaction(tenant: _Tenant):
    """The step's refusals are the tool's; either way nothing is kept."""
    with tenant.transaction() as conn:
        try:
            yield conn
        except ingest.IngestError as e:
            raise Refusal(str(e)) from None


def _resolved_cards(lines: list[dict]) -> list[dict]:
    cards = [line for line in lines if line["resolved"]]
    if not cards:
        raise Refusal("nothing to commit: no line resolved")
    return cards


def _import_list(tenant: _Tenant, args: dict) -> dict:
    with _ingest_transaction(tenant) as conn:
        parsed = ingest.parse_csv(args["text"], args.get("format", "auto"))
        lines = ingest.resolve_csv(conn, parsed)["resolved"]
        _correct_lines(conn, lines, args.get("corrections", []), "name")
        result = {"format": parsed["format"], "lines": lines}
        if args.get("commit"):
            result["committed"] = ingest.commit_csv(conn, {
                **_commit_target(conn, args),
                "format": parsed["format"],
                "cards": _resolved_cards(lines),
                "batch_name": args.get("batch_name") or f"CSV import {now_iso()[:10]}",
            })
        return result


def _import_ids(tenant: _Tenant, args: dict) -> dict:
    with _ingest_transaction(tenant) as conn:
        found = ingest.resolve_ids(conn, {"entries": args["lines"]})
        lines = sorted(
            [{**line, "resolved": True, "error": None} for line in found["resolved"]]
            + [{**line, "resolved": False, "printing_id": None} for line in found["failed"]],
            key=lambda line: line["index"])
        _correct_lines(conn, lines, args.get("corrections", []), "card_name")
        result = {"lines": lines}
        if args.get("commit"):
            result["committed"] = ingest.commit_ids(conn, {
                **_commit_target(conn, args),
                "cards": _resolved_cards(lines),
                "condition": args.get("condition", "Near Mint"),
                "batch_name": args.get("batch_name") or f"Manual ID import {now_iso()[:10]}",
            })
        return result


def _import_order(tenant: _Tenant, args: dict) -> dict:
    try:
        orders = ingest.parse_orders({"text": args["text"], "format": args.get("format", "auto")})
    except ValueError as e:
        raise Refusal(f"Failed to parse order: {e}") from None
    if not any(order["items"] for order in orders):
        raise Refusal("no order found in the text")
    skipped_orders = {int(i) for i in args.get("skip_orders", [])}
    corrections = args.get("corrections", [])
    for index in sorted(skipped_orders | {int(c["order"]) for c in corrections}):
        if not 0 <= index < len(orders):
            raise Refusal(f"no order {index}; the text has {len(orders)}")

    with _ingest_transaction(tenant) as conn:
        left_out = set()

        def correct(resolved):
            for correction in corrections:
                o, i = int(correction["order"]), int(correction["index"])
                items = resolved[o].items
                if not 0 <= i < len(items):
                    raise Refusal(f"no line {i} in order {o}; it has {len(items)}")
                item = items[i]
                if correction["printing_id"] is None:
                    left_out.add((o, i))
                    item.printing_id, item.error = None, _SKIPPED
                    continue
                fields = _printing_fields(conn, correction["printing_id"])
                left_out.discard((o, i))
                item.printing_id, item.error = fields["printing_id"], None
                item.card_name, item.image_uri = fields["name"], fields["image_uri"]
                item.set_code = fields["set_code"]
                item.collector_number = fields["collector_number"]

        resolved = ingest.resolve_order_data(conn, orders, correct)
        shown = [
            {**order, "order": o,
             "items": [{**item, "index": i} for i, item in enumerate(order["items"])]}
            for o, order in enumerate(resolved)
        ]
        result = {"orders": shown}
        if args.get("commit"):
            wanted = []
            for o, order in enumerate(resolved):
                items = [item for i, item in enumerate(order["items"]) if (o, i) not in left_out]
                # An order whose every line is left out is left out with them.
                if o not in skipped_orders and (items or not order["items"]):
                    wanted.append({**order, "items": items})
            if not wanted:
                raise Refusal("nothing to commit: every order is left out")
            result["committed"] = ingest.commit_order_data(conn, {
                **_commit_target(conn, args), "orders": wanted,
                "status": args.get("status", "ordered")})
        return result


def _batch_document(conn, batch_id: int) -> dict:
    """The batch and its cards, each with its state and where it is."""
    repo = BatchRepository(conn)
    batch = ingest.require_batch(repo, batch_id)
    copies = CollectionRepository(conn)
    where = {}
    cards = repo.get_cards(batch_id)
    for printing_id in dict.fromkeys(card["printing_id"] for card in cards):
        where.update({c["copy_id"]: c for c in copies.copies_of(printing_id)})
    return {
        "batch": batch,
        "cards": [
            {**where[card["id"]],
             **{k: card[k] for k in
                ("printing_id", "name", "set_code", "collector_number", "rarity")}}
            for card in cards
        ],
    }


def _list_batches(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return {"batches": BatchRepository(conn).list_all(batch_type=args.get("type"))}


def _get_batch(tenant: _Tenant, args: dict) -> dict:
    with _ingest_transaction(tenant) as conn:
        return _batch_document(conn, int(args["id"]))


def _prepare_update_batch(args: dict) -> dict:
    return _refuse_unknown_keys(
        args, "update_batch", ("id", "name", "product_type", "set_code", "notes"))


def _update_batch(tenant: _Tenant, args: dict) -> dict:
    batch_id = int(args["id"])
    data = _patch(args)
    if "name" in data and not (data["name"] or "").strip():
        raise Refusal("name is required")
    with _ingest_transaction(tenant) as conn:
        ingest.update_batch(conn, batch_id, data)
        return _batch_document(conn, batch_id)


def _assign_batch_to_deck(tenant: _Tenant, args: dict) -> dict:
    batch_id = int(args["id"])
    with _ingest_transaction(tenant) as conn:
        assigned = ingest.assign_batch_to_deck(
            conn, batch_id, int(args["deck_id"]), args.get("zone", "mainboard"))
        return {"assigned": assigned, **_batch_document(conn, batch_id)}


def _delete_batch(tenant: _Tenant, args: dict) -> dict:
    batch_id = int(args["id"])
    with _ingest_transaction(tenant) as conn:
        result = ingest.delete_batch(conn, batch_id)
        return {"deleted": batch_id, "deleted_cards": result["deleted_cards"]}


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

_LINE = _object(
    {
        "printing_id": _STRING,
        "qty": {"type": "integer", "minimum": 1, "maximum": 1000},
        "zone": {"type": "string", "enum": ZONES, "default": "mainboard"},
        "finish": _STRING,
    },
    ("printing_id", "qty"),
)

_CUBE_LINE = _object(
    {"oracle_id": _STRING, "qty": {"type": "integer", "minimum": 1, "maximum": 1000},
     "printing_id": _NULLABLE_STRING},
    ("oracle_id", "qty"),
)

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
        "condition, status, deck_id and deck_name (null when on no deck), binder_id and "
        "binder_name (null when in no binder), cube_id and cube_name (null when no cube "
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
        "delete_copy",
        "Delete one copy from the collection for good, with its ingest lineage, as the "
        "website's delete does. Only an owned or ordered copy that no deck or cube holds "
        "can be deleted; to record that a copy was sold, traded, lost or the like, use "
        "set_copy_status.",
        _object({"copy_id": _ID}, ("copy_id",)),
        _delete_copy),
    ToolSpec(
        "add_copy",
        "Add owned copies of a printing to the caller's collection, the way the website's "
        "add does. qty defaults to 1 and condition to Near Mint. finish defaults to the "
        "printing's only finish; a printing with several needs finish given, and a finish "
        "the printing lacks is refused with the finishes it has named. The new copies are "
        "owned and on no deck or binder, so search_cards is:unassigned finds them and "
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
        "How many copies are owned, reserved by decks and free to reserve, and how many "
        "decks and deck groups there are.",
        _object(), _collection_summary),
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
        "otherwise out_copy_id is freed. A copy in a binder leaves its binder. Refused, "
        "changing nothing, when a copy is unknown, the copies are different cards, "
        "out_copy_id is not in the deck, or in_copy_id is not owned or already in the deck. "
        "Returns what get_deck returns; the line comes back under in_copy_id's printing "
        "and finish.",
        _object({"id": _ID, "out_copy_id": _ID, "in_copy_id": _ID},
                ("id", "out_copy_id", "in_copy_id")),
        _swap_deck_copy),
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
        "The user's cubes, each with its description, source rule (null unless its list "
        "was generated by build_cube_list), number of lines and number of cards. A cube "
        "holds copies only through hold_cube_copies.",
        _object(), _list_cubes),
    ToolSpec(
        "get_cube",
        "One cube: its description, source rule, its lines (card oracle_id and name, qty, "
        "preferred printing_id or null; and per line where the copies that could fill it "
        "stand, any printing filling it: held, on_order, free and elsewhere (copy lists, "
        "elsewhere with each copy's holder deck, cube or binder) and counts {held, on_order, "
        "free, elsewhere, short, to_buy}), not_on_list (held copies filling no line: cards "
        "off the list and copies past a line's qty), buy_list (lines with to_buy > 0 "
        "with qty to buy and preferred printing_id or null), its packs (deck id, name, card count), the copies it "
        "holds (copy_id, printing_id, finish, the list line it fills or null, and pack_id: "
        "the pack deck holding it, null for a copy the cube holds directly; a pack's "
        "copies are included) and its change log (one entry per line added, cut "
        "or changed, with time and before and after).",
        _DECK_ID, _get_cube),
    ToolSpec(
        "create_cube", "Create a cube with an empty list. Names are unique.",
        _object({"name": _STRING, "description": _STRING}, ("name",)), _create_cube),
    ToolSpec(
        "update_cube",
        "Rename a cube or change its description. Partial: an absent key is left "
        "unchanged, and null (or an empty string) clears the description. The list is "
        "untouched. Returns what get_cube returns.",
        _object({"id": _ID, "name": _STRING, "description": _NULLABLE_STRING}, ("id",)),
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
        "Take owned copies for a cube, by copy id. Each must be owned, in no binder and "
        "held by no deck or cube; otherwise the whole call is refused, naming each copy "
        "and why, and nothing changes. A held copy is reserved: no deck can take it. "
        "Editing the cube's list never moves a copy. Returns what get_cube returns.",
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
        f"{_ORDER_LINES_HELP} An order_number already recorded for the same seller_name "
        "is refused. Returns what get_order returns.",
        _object({**_ORDER_PROPERTIES, "lines": _ORDER_LINES}, ("lines",)),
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
        f"Add copies to an order. {_ORDER_LINES_HELP} Returns what get_order returns.",
        _object({"id": _ID, "lines": _ORDER_LINES}, ("id", "lines")),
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
        "import_list",
        "Import a CSV export of another collection site (moxfield, archidekt, deckbox) or a "
        "text deck list (decklist: '<qty> <name> (<SET>) <number> [*F*]'), as the CSV "
        "import page does; format defaults to auto-detect. "
        f"{_IMPORT_HELP} {_BATCH_IMPORT_HELP}",
        _object({"text": _STRING,
                 "format": {**_STRING, "enum": ["auto", *IMPORTERS]},
                 "corrections": _CORRECTIONS, **_BATCH_PROPERTIES}, ("text",)),
        _import_list),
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
                 "format": {**_STRING, "enum": list(_ORDER_FORMATS)},
                 "corrections": {"type": "array", "items": _object(
                     {"order": {"type": "integer", "minimum": 0}, **_CORRECTION},
                     ("order", "index", "printing_id"))},
                 "skip_orders": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                 "status": {**_STRING, "enum": ["ordered", "owned"]},
                 **_COMMIT_PROPERTIES}, ("text",)),
        _import_order),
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
        _import_ids),
    ToolSpec(
        "list_batches",
        "The import batches, newest first, as the Batches page lists them: id, name, "
        "batch_type, card_count, deck and the rest. Order batches appear only with "
        "type: order.",
        _object({"type": _STRING}), _list_batches),
    ToolSpec(
        "get_batch",
        "One batch and its cards, each with copy_id, printing_id, name, set_code, "
        "collector_number, finish, condition, status, and the deck, binder or cube "
        "holding it.",
        _object({"id": _ID}, ("id",)), _get_batch),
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
        "changing nothing, when any of them is already on a deck, cube or binder. Returns "
        "assigned and what get_batch returns.",
        _object({"id": _ID, "deck_id": _ID,
                 "zone": {**_STRING, "enum": ZONES, "default": "mainboard"}},
                ("id", "deck_id")),
        _assign_batch_to_deck),
    ToolSpec(
        "delete_batch",
        "Undo an import: delete the batch and the copies it added. Refused, naming them, "
        "once any has moved (no longer owned, or on a deck, cube or binder; release_deck "
        "first). An order's batch holds no import to undo: delete_copy its copies, then "
        "delete_order, and delete_batch then removes the emptied batch.",
        _object({"id": _ID}, ("id",)), _delete_batch),
)

_BY_NAME = {tool.name: tool for tool in TOOLS}
_VALIDATORS = {tool.name: Draft202012Validator(tool.input_schema) for tool in TOOLS}
_EXTRA_CHECKS: dict[str, Callable[[dict], str | None]] = {"get_card": _check_get_card}


def _check_arguments(name: str, arguments: dict) -> None:
    error = next(_VALIDATORS[name].iter_errors(arguments), None)
    if error is not None:
        raise MCPError(INVALID_PARAMS, f"invalid arguments for {name}: {error.message}")
    check = _EXTRA_CHECKS.get(name)
    problem = None if check is None else check(arguments)
    if problem is not None:
        raise MCPError(INVALID_PARAMS, f"invalid arguments for {name}: {problem}")


def _result(value: Any) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(value))], structured_content=value)


def build_server(db_path: str) -> Server:
    tenant = _Tenant(db_path)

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

    def __init__(self, db_path: str):
        self._server = build_server(db_path)
        self._apps: dict[asyncio.AbstractEventLoop, StreamableHTTPASGIApp] = {}

    @contextlib.asynccontextmanager
    async def run(self):
        manager = StreamableHTTPSessionManager(self._server, json_response=True, stateless=True)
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
