"""``/mcp``: dumpster-kit's v1 tool contract over Streamable HTTP.

``McpEndpoint`` is the ASGI app the route table mounts. Who is calling is settled
before a request gets here (``mcp_auth`` admits the bearer, the tenant middleware
binds the tenant), so a tool only ever opens the caller's own database. No SQL
lives here: each tool calls a function an ``/api`` route also calls, or a
repository method. The tools are in ``mtg_collector/mcp_tools``, whose modules
each export their ``TOOLS``; this module holds what they share.

The SDK's low-level server is used because the contract wants an unknown tool
answered as a JSON-RPC error; its high-level server answers with a tool result.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import os
import pkgutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass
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

from mtg_collector import mcp_tools
from mtg_collector.db.models import DECK_STATE_CONSTRUCTED, DECK_ZONES, DeckRepository
from mtg_collector.services.pack_generator import PackGenerator
from mtg_collector.tenancy.connection import tenant_connection, tenant_db_path

SERVER_NAME = "deckdumpster"
#: The SDK stops a request at 4 MiB, which refuses ordinary phone photos. The
#: Upload page has no limit of its own; Cloudflare, in front of the site, stops a
#: request at 100 MB, so this is the same bound.
MAX_REQUEST_BYTES = 100 * 1024 * 1024
ZONES = list(DECK_ZONES)
MAX_CARD_BATCH = 500
_SQLITE_INT_MAX = 2**63 - 1


class Refusal(Exception):
    """The call was well formed and the answer is no: an ``isError`` result.

    ``data``, when given, is the result's structured content beside the sentence.
    """

    def __init__(self, message: str, data: dict | None = None):
        super().__init__(message)
        self.data = data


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
    #: Runs after the schema check, for a rule the schema cannot state: returns
    #: what is wrong with the arguments, or None.
    check: Callable[[dict], str | None] = lambda arguments: None


def _object(properties: dict | None = None, required: tuple = ()) -> dict:
    schema = {"type": "object", "properties": properties or {}, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return schema


_STRING = {"type": "string"}
_ID = {"type": "integer", "minimum": 1, "maximum": _SQLITE_INT_MAX}
_NULLABLE_ID = {**_ID, "type": ["integer", "null"]}
_DECK_ID = _object({"id": _ID}, ("id",))


def _offered_finish(conn, printing_id: str, finish: str | None) -> str:
    from mtg_collector.routes.collection import offered_finish

    try:
        return offered_finish(conn, printing_id, finish)
    except ValueError as e:
        raise Refusal(str(e)) from None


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
        "condition": card["condition"],
        "status": card["status"],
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


_STRING_LIST = {"type": "array", "items": _STRING, "minItems": 1, "maxItems": 200}


def _unknown_cube(cube_id) -> Refusal:
    return Refusal(f"not found: cube {cube_id}")


_NULLABLE_STRING = {"type": ["string", "null"]}
_NULLABLE_NUMBER = {"type": ["number", "null"]}

class Registry:
    """The tools served, by name."""

    def __init__(self, tools: Iterable[ToolSpec]):
        self._tools: dict[str, ToolSpec] = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"two tools are named {tool.name!r}")
            self._tools[tool.name] = tool
        self._validators = {
            name: Draft202012Validator(tool.input_schema) for name, tool in self._tools.items()}

    def __iter__(self):
        return iter(self._tools.values())

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def check_arguments(self, tool: ToolSpec, arguments: dict) -> None:
        error = next(self._validators[tool.name].iter_errors(arguments), None)
        problem = error.message if error is not None else tool.check(arguments)
        if problem is not None:
            raise MCPError(INVALID_PARAMS, f"invalid arguments for {tool.name}: {problem}")


def load_registry() -> Registry:
    """Every ``TOOLS`` of every module in ``mcp_tools``.

    Imported on call: those modules import what they share from this one.
    """
    return Registry(
        tool
        for module in pkgutil.iter_modules(mcp_tools.__path__, f"{mcp_tools.__name__}.")
        for tool in importlib.import_module(module.name).TOOLS)


def _result(value: Any) -> CallToolResult:
    text = json.dumps(value)
    # Re-read, so a service's integer keys are the strings a client sees either way.
    return CallToolResult(
        content=[TextContent(type="text", text=text)], structured_content=json.loads(text))


def build_server(db_path: str, generator: PackGenerator | None) -> Server:
    tenant = _Tenant(db_path, generator)
    registry = load_registry()

    async def list_tools(ctx, params) -> ListToolsResult:
        return ListToolsResult(tools=[
            McpTool(name=t.name, description=t.description, input_schema=t.input_schema)
            for t in registry
        ])

    async def call_tool(ctx, params) -> CallToolResult:
        tool = registry.get(params.name)
        if tool is None:
            raise MCPError(INVALID_PARAMS, f"unknown tool {params.name!r}")
        try:
            arguments = tool.prepare(params.arguments or {})
            registry.check_arguments(tool, arguments)
            # The worker thread gets a copy of the context, tenant binding included.
            value = await anyio.to_thread.run_sync(tool.handler, tenant, arguments)
        except Refusal as refusal:
            return CallToolResult(
                content=[TextContent(type="text", text=str(refusal))], is_error=True,
                structured_content=refusal.data)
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
