"""The ASGI front door: the only listener.

Every request passes the tenant middleware, which resolves a ``TenantId`` and
binds it for the duration of the request. The routes are FastAPI handlers in
``mtg_collector/routes/``, a module a family; the last one, ``routes/pages.py``,
serves the pages, the static files and the 404.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
from pathlib import Path

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import JSONResponse

from mtg_collector.access import AccessDenied
from mtg_collector.cli.page_routes import (
    DRAFT_PATH,
    DRAFT_ROUTE,
    INVITE_PATH,
    INVITE_ROUTE,
)
from mtg_collector.http_cache import CACHE_HASHED_ASSET, CACHE_IMAGE_REDIRECT
from mtg_collector.mcp_auth import McpAuth
from mtg_collector.mcp_server import McpEndpoint
from mtg_collector.oidc import OidcMiddleware
from mtg_collector.routes import batches as batches_routes
from mtg_collector.routes import binders as binders_routes
from mtg_collector.routes import boxes as boxes_routes
from mtg_collector.routes import catalog as catalog_routes
from mtg_collector.routes import collection as collection_routes
from mtg_collector.routes import cubes as cubes_routes
from mtg_collector.routes import deck_builder as deck_builder_routes
from mtg_collector.routes import decks as decks_routes
from mtg_collector.routes import drafts as drafts_routes
from mtg_collector.routes import friends as friends_routes
from mtg_collector.routes import ingest as ingest_routes
from mtg_collector.routes import jumpstart as jumpstart_routes
from mtg_collector.routes import orders as orders_routes
from mtg_collector.routes import pages as pages_routes
from mtg_collector.routes import precons as precons_routes
from mtg_collector.routes import sealed as sealed_routes
from mtg_collector.routes import settings as settings_routes
from mtg_collector.routes import views as views_routes
from mtg_collector.routes import wishlist as wishlist_routes
from mtg_collector.table_access import (
    TABLE_WRITE_PATH,
    TableAccessMiddleware,
    table_write_refusal,
)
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
# An invite link and a finished draft are the pages a stranger may open (GET only).
# Signed in or not, each is served; the identity, when there is one, only changes what
# it reads.
PUBLIC_ROUTES = _OPS_PROBES + _METADATA_ROUTES + (INVITE_ROUTE, DRAFT_ROUTE)

# N4: a tenant response cached at the edge would be served to another tenant.
CACHE_TENANT = "private, no-store"
VARY_TENANT = "Cookie, Cf-Access-Jwt-Assertion, Accept-Encoding"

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
        if scope["type"] == "http" and TABLE_WRITE_PATH.fullmatch(scope["path"]):
            refusal = table_write_refusal(scope)
            if refusal is not None:
                status, detail = refusal
                if self.multi:
                    await self._refuse(send, status, detail)
                else:
                    await JSONResponse({"error": detail}, status_code=status)(
                        scope, receive, send)
                return
            scope["mtgc.table_writer"] = True
            await self.app(scope, receive, self._private(send) if self.multi else send)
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
        public = scope["method"] == "GET" and (INVITE_PATH.fullmatch(scope["path"])
                                              or DRAFT_PATH.fullmatch(scope["path"]))
        try:
            tenant = await asyncio.to_thread(self.resolver.resolve, scope)
        except (AccessDenied, Forbidden) as exc:
            if public:
                # No tenant is bound. Signed in without an account is told apart
                # from signed out, and the page says which.
                scope["mtgc.visitor"] = True
                if isinstance(exc, Forbidden):
                    scope["mtgc.no_account"] = True
                await self.app(scope, receive, self._private(send))
                return
            if isinstance(exc, AccessDenied):
                await self._refuse(send, 401, str(exc))
                return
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


async def _health(request: Request):
    return JSONResponse({"ok": True, "build": os.environ.get("MTGC_BUILD_ID") or None})


def create_app(generator, static_dir: Path, db_path: str, resolver=None,
               multi: bool = False, oidc=None) -> FastAPI:
    """The app: tenant middleware in front of the families' routes."""
    mcp = McpEndpoint(db_path, generator)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        async with mcp.run():
            yield

    # No /docs, /redoc or /openapi.json: those paths are 404 like any other.
    resolved = resolver or SingleTenantResolver()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(TenantMiddleware, resolver=resolved, multi=multi)
    if oidc is not None:
        # Added last, so outermost: no human path reaches the tenant layer unsigned.
        also = getattr(resolver, "carries_valid_access", None) if multi else None
        learn = getattr(resolver, "learn_subject", None) if multi else None
        lookup = getattr(resolver, "subject_email", None) if multi else None
        bound = getattr(resolver, "machine_bound", None) if multi else None
        refused = functools.partial(pages_routes.refused_invite, static_dir) if multi else None
        app.add_middleware(OidcMiddleware, oidc=oidc, also_accepts=also, multi=multi,
                           learn_subject=learn, subject_email=lookup, machine_bound=bound,
                           refused_invite=refused)
    # Outermost: the table's page reads the sign-in and account refusals too.
    app.add_middleware(TableAccessMiddleware)
    app.add_route("/health", _health, methods=["GET"], include_in_schema=False)
    # Starlette matches in registration order, so the pages router goes last.
    app.include_router(batches_routes.create_router(db_path))
    app.include_router(binders_routes.create_router(db_path))
    app.include_router(boxes_routes.create_router(db_path))
    app.include_router(catalog_routes.create_router(db_path, generator))
    app.include_router(collection_routes.create_router(db_path))
    app.include_router(cubes_routes.create_router(db_path))
    app.include_router(deck_builder_routes.create_router(db_path))
    app.include_router(decks_routes.create_router(db_path))
    app.include_router(drafts_routes.create_router(db_path, resolver=resolved))
    app.include_router(friends_routes.create_router(db_path))
    app.include_router(ingest_routes.create_router(db_path))
    app.include_router(jumpstart_routes.create_router(db_path))
    app.include_router(orders_routes.create_router(db_path))
    app.include_router(precons_routes.create_router(db_path))
    app.include_router(sealed_routes.create_router(db_path, generator))
    app.include_router(settings_routes.create_router(db_path))
    app.include_router(views_routes.create_router(db_path))
    app.include_router(wishlist_routes.create_router(db_path))
    app.add_route("/mcp", mcp, methods=["GET", "POST", "DELETE"], include_in_schema=False)
    app.include_router(pages_routes.create_router(static_dir, db_path))
    return app
