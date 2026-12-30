"""The ASGI front door: the only listener (multi-tenancy N3, a strangler).

Every request passes the tenant middleware, which resolves a ``TenantId`` and
binds it for the duration of the request. A route then either is a native
FastAPI handler or falls through to the legacy adapter, which runs the existing
``CrackPackHandler`` logic unchanged against the request and relays what it
wrote. Routes move to native handlers family by family; the adapter shrinks to
nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import email.message
import io
import json
import os
import sys
import threading
import traceback
from pathlib import Path

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse

from mtg_collector.access import AccessDenied
from mtg_collector.cli.crack_pack_server import CrackPackHandler
from mtg_collector.http_cache import CACHE_HASHED_ASSET, CACHE_IMAGE_REDIRECT
from mtg_collector.mcp_auth import McpAuth
from mtg_collector.mcp_server import McpEndpoint
from mtg_collector.oidc import OidcMiddleware
from mtg_collector.routes import batches as batches_routes
from mtg_collector.routes import binders as binders_routes
from mtg_collector.routes import boxes as boxes_routes
from mtg_collector.routes import collection as collection_routes
from mtg_collector.routes import cubes as cubes_routes
from mtg_collector.routes import deck_builder as deck_builder_routes
from mtg_collector.routes import decks as decks_routes
from mtg_collector.routes import ingest as ingest_routes
from mtg_collector.routes import jumpstart as jumpstart_routes
from mtg_collector.routes import orders as orders_routes
from mtg_collector.routes import precons as precons_routes
from mtg_collector.routes import sealed as sealed_routes
from mtg_collector.routes import views as views_routes
from mtg_collector.routes import wishlist as wishlist_routes
from mtg_collector.tenancy import Forbidden, SingleTenantResolver, bind

# The only routes served without an identity in multi-tenant mode: ops probes
# (serving-check, backup-check, cdn-check) and the RFC 9728 metadata a client
# reads before it holds a token (answered by OidcMiddleware). A ratchet test pins
# this tuple; a route joins it by a reviewed edit here, never by a handler opting out.
_OPS_PROBES = ("/health", "/api/backup-status")
# OidcMiddleware answers these before the tenant layer, and only with the resource
# server on. The tenant layer never skips them: off, they demand an identity like
# any other path.
_METADATA_ROUTES = ("/.well-known/oauth-protected-resource/mcp",
                    "/.well-known/oauth-protected-resource")
PUBLIC_ROUTES = _OPS_PROBES + _METADATA_ROUTES

# N4: a tenant response cached at the edge would be served to another tenant.
CACHE_TENANT = "private, no-store"
VARY_TENANT = "Cookie, Cf-Access-Jwt-Assertion, Accept-Encoding"

LEGACY_METHODS = ["GET", "POST", "PUT", "DELETE"]

# The handler writes a raw HTTP/1.1 response; these are the framing headers the
# ASGI server owns and would otherwise duplicate or contradict.
_SERVER_OWNED = {"connection", "keep-alive", "transfer-encoding", "server", "date"}


class TenantMiddleware:
    """Resolve the tenant, bind it, run the request inside the binding.

    ``multi`` is multi-tenant mode: the resolver may refuse (401 bad or absent
    identity, 403 unbound), the ops probes skip resolution and bind no tenant,
    and every response but a content-addressed asset is ``private, no-store``.
    """

    def __init__(self, app, resolver, multi: bool = False):
        self.app = app
        self.resolver = resolver
        self.multi = multi

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        # An access token OidcMiddleware admitted: accepted once a tenant is bound.
        bearer = scope.get("mtgc.bearer_user")
        if not self.multi:
            if bearer is not None:
                McpAuth.accepted(bearer)
            with bind(self.resolver.resolve(scope)):
                await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            raise RuntimeError("multi-tenant mode serves http only")
        if scope["path"] in _OPS_PROBES:
            await self.app(scope, receive, self._private(send))
            return
        try:
            tenant = await asyncio.to_thread(self.resolver.resolve, scope)
        except AccessDenied as exc:
            await self._refuse(send, 401, str(exc))
            return
        except Forbidden as exc:
            if bearer is not None:
                McpAuth.refused("no_tenant")
            await self._refuse(send, 403, str(exc))
            return
        if bearer is not None:
            McpAuth.accepted(bearer)
        with bind(tenant):
            await self.app(scope, receive, self._private(send))

    @staticmethod
    def _private(send):
        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message["headers"]
                           if k.lower() not in (b"cache-control", b"etag", b"vary")]
                original = [v for k, v in message["headers"] if k.lower() == b"cache-control"]
                kept = original and (
                    original[-1].decode("latin-1") == CACHE_HASHED_ASSET
                    or (message["status"] == 302
                        and original[-1].decode("latin-1") == CACHE_IMAGE_REDIRECT))
                if kept and message["status"] == 302:
                    # A signed-link redirect: its own short window, still keyed on identity.
                    headers.append((b"cache-control", CACHE_IMAGE_REDIRECT.encode()))
                    headers.append((b"vary", VARY_TENANT.encode()))
                    message = {**message, "headers": headers}
                elif kept:
                    message = {**message, "headers": message["headers"]}
                else:
                    headers.append((b"cache-control", CACHE_TENANT.encode()))
                    # Belt and braces: a cache that stores despite no-store
                    # (an edge rule overriding origin) must still key on identity.
                    headers.append((b"vary", VARY_TENANT.encode()))
                    message = {**message, "headers": headers}
            await send(message)
        return wrapped

    async def _refuse(self, send, status: int, detail: str):
        body = json.dumps({"error": detail}).encode()
        await self._private(send)({
            "type": "http.response.start", "status": status,
            "headers": [(b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})


class _Pipe:
    """The handler's wfile: bytes cross from its thread into an asyncio queue."""

    def __init__(self, loop, queue):
        self._loop = loop
        self._queue = queue

    def write(self, data):
        self._loop.call_soon_threadsafe(self._queue.put_nowait, bytes(data))
        return len(data)

    def flush(self):
        pass


class _AdaptedHandler(CrackPackHandler):
    """CrackPackHandler fed from an ASGI request instead of a socket."""

    def __init__(self, generator, static_dir, db_path, *, request, pipe):
        self._adapted = request
        self._pipe = pipe
        super().__init__(generator, static_dir, db_path, None, request["client"], None)

    def setup(self):
        self.rfile = io.BytesIO(self._adapted["body"])
        self.wfile = self._pipe

    def handle(self):
        req = self._adapted
        self.command = req["method"]
        self.path = req["target"]
        self.request_version = "HTTP/1.1"
        self.requestline = f"{self.command} {self.path} HTTP/1.1"
        self.close_connection = True
        self.headers = req["headers"]
        getattr(self, "do_" + self.command)()

    def finish(self):
        pass


def _message_headers(scope, body: bytes) -> email.message.Message:
    msg = email.message.Message()
    for key, value in scope["headers"]:
        name = key.decode("latin-1")
        if name.lower() in ("content-length", "transfer-encoding"):
            continue
        msg.add_header(name, value.decode("latin-1"))
    if body or scope["method"] in ("POST", "PUT"):
        msg.add_header("Content-Length", str(len(body)))
    return msg


def make_legacy_endpoint(generator, static_dir: Path, db_path: str):
    async def legacy(request: Request):
        scope = request.scope
        body = await request.body()
        target = scope["raw_path"].decode("latin-1")
        if scope["query_string"]:
            target += "?" + scope["query_string"].decode("latin-1")
        adapted = {
            "method": scope["method"],
            "target": target,
            "headers": _message_headers(scope, body),
            "body": body,
            "client": tuple(scope["client"]) if scope.get("client") else ("", 0),
        }

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        pipe = _Pipe(loop, queue)
        ctx = contextvars.copy_context()

        def run():
            try:
                ctx.run(_AdaptedHandler, generator, static_dir, db_path,
                        request=adapted, pipe=pipe)
            except BaseException as exc:
                traceback.print_exc(file=sys.stderr)
                loop.call_soon_threadsafe(queue.put_nowait, exc)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        threading.Thread(target=run, daemon=True).start()

        buf = b""
        while b"\r\n\r\n" not in buf:
            item = await queue.get()
            if item is None:
                raise RuntimeError("legacy handler wrote no response")
            if isinstance(item, BaseException):
                raise item
            buf += item
        head, _, first = buf.partition(b"\r\n\r\n")
        lines = head.split(b"\r\n")
        status = int(lines[0].split()[1])
        headers = []
        for line in lines[1:]:
            name, _, value = line.partition(b":")
            if name.strip().lower().decode("latin-1") not in _SERVER_OWNED:
                headers.append((name.strip().lower(), value.strip()))

        async def body_iter():
            if first:
                yield first
            while True:
                chunk = await queue.get()
                if chunk is None:
                    return
                if isinstance(chunk, BaseException):
                    raise chunk
                yield chunk

        response = StreamingResponse(body_iter(), status_code=status)
        response.raw_headers = headers
        return response

    return legacy


async def _health(request: Request):
    return JSONResponse({"ok": True, "build": os.environ.get("MTGC_BUILD_ID") or None})


def create_app(generator, static_dir: Path, db_path: str, resolver=None,
               multi: bool = False, oidc=None) -> FastAPI:
    """The app: tenant middleware in front, the legacy adapter behind every path."""
    mcp = McpEndpoint(db_path, generator)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        async with mcp.run():
            yield

    # No /docs, /redoc or /openapi.json yet: the legacy server never served
    # them, and the adapter must see every path it served.
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(TenantMiddleware, resolver=resolver or SingleTenantResolver(),
                       multi=multi)
    if oidc is not None:
        # Added last, so outermost: no human path reaches the tenant layer unsigned.
        also = getattr(resolver, "carries_valid_access", None) if multi else None
        learn = getattr(resolver, "learn_subject", None) if multi else None
        lookup = getattr(resolver, "subject_email", None) if multi else None
        bound = getattr(resolver, "machine_bound", None) if multi else None
        app.add_middleware(OidcMiddleware, oidc=oidc, also_accepts=also, multi=multi,
                           learn_subject=learn, subject_email=lookup, machine_bound=bound)
    app.add_route("/health", _health, methods=["GET"], include_in_schema=False)
    # Native families first; Starlette matches in registration order, so
    # anything they do not claim falls through to the adapter below.
    app.include_router(batches_routes.create_router(db_path))
    app.include_router(binders_routes.create_router(db_path))
    app.include_router(boxes_routes.create_router(db_path))
    app.include_router(collection_routes.create_router(db_path))
    app.include_router(cubes_routes.create_router(db_path))
    app.include_router(deck_builder_routes.create_router(db_path))
    app.include_router(decks_routes.create_router(db_path))
    app.include_router(ingest_routes.create_router(db_path))
    app.include_router(jumpstart_routes.create_router(db_path))
    app.include_router(orders_routes.create_router(db_path))
    app.include_router(precons_routes.create_router(db_path))
    app.include_router(sealed_routes.create_router(db_path, generator))
    app.include_router(views_routes.create_router(db_path))
    app.include_router(wishlist_routes.create_router(db_path))
    app.add_route("/mcp", mcp, methods=["GET", "POST", "DELETE"], include_in_schema=False)
    app.add_route(
        "/{path:path}",
        make_legacy_endpoint(generator, static_dir, db_path),
        methods=LEGACY_METHODS,
        include_in_schema=False,
    )
    return app
