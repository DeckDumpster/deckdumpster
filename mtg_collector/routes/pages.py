"""The HTML pages, the static files, and the answer to a path nothing serves."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import APIRouter, Request
from starlette.responses import HTMLResponse, RedirectResponse

from mtg_collector.access import drafts_enabled, sharing_enabled
from mtg_collector.cli.page_routes import INVITE_PATH, PageRoute, match_page_route
from mtg_collector.http_cache import CACHE_DOCUMENT, CACHE_HASHED_ASSET
from mtg_collector.native_reply import (
    Json,
    raw_path,
    request_tenant_id,
    respond,
    send,
    tenant_opener,
)
from mtg_collector.routes.settings import get_settings
from mtg_collector.services import friends
from mtg_collector.static_assets import hasher_for
from mtg_collector.tenancy.context import current_tenant

#: Every method the last route takes; Starlette adds HEAD to a GET route.
_METHODS = ["GET", "POST", "PUT", "DELETE"]

_HTML = "text/html; charset=utf-8"
_CONTENT_TYPES = {
    ".html": _HTML,
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".ico": "image/x-icon",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".eot": "application/vnd.ms-fontobject",
    ".svg": "image/svg+xml",
}


def _not_found(request: Request):
    return respond(request, Json({"error": "Not found"}, 404))


def _normalize_page_path(path: str) -> str:
    """Drop a trailing slash from a page path: `/sets/` is `/sets`.

    Every page route here is a pair -- an exact match for the parent (`/sets`,
    `/decks`, `/orders`) and a prefix match for the child (`/sets/:code`,
    `/decks/:id`) -- and a trailing slash falls to the child with an empty
    name.  `/sets/` served the binder grid for a set whose code was `""`, which
    rendered as a set you own nothing from.  A trailing slash is not a request
    for a child called nothing, so it is stripped once here rather than guarded
    at each of the pairs.

    API paths are left exactly as they arrive.  They are built by our own JS
    rather than typed, and `/api/set-browse/` has to keep reaching its handler
    so the answer is a 400 naming the empty code -- normalising it away would
    turn that into a bare 404.
    """
    if path.startswith("/api/"):
        return path
    return path.rstrip("/") or "/"


_STYLESHEET = re.compile(r'<link rel="stylesheet" href="/static/([^"]+)">')
_SCRIPT = re.compile(r'<script src="/static/([^"]+)"></script>')


def _invite_document(static_dir: Path, view: dict) -> str:
    """invite.html with what the link reads written into it."""
    html = (static_dir / "invite.html").read_text(encoding="utf-8")
    # "<" escaped: an email or a name must not be able to end the script.
    return html.replace("/*INIT_DATA*/", json.dumps(view).replace("<", "\\u003c"))


def _self_contained(static_dir: Path, html: str) -> str:
    """The page with its stylesheets and scripts inside it: /static is closed to
    someone without an account."""
    def inline(tag):
        return lambda m: f"<{tag}>{(static_dir / m[1]).read_text(encoding='utf-8')}</{tag}>"

    return _SCRIPT.sub(inline("script"), _STYLESHEET.sub(inline("style"), html))


def refused_invite(static_dir: Path, token: str) -> HTMLResponse:
    """The invite page for a sign-in that was refused, so has no session."""
    view = {**friends.open_invite(token, None, signed_in=True), "account": False}
    return HTMLResponse(_self_contained(static_dir, _invite_document(static_dir, view)),
                        status_code=403, headers={"Cache-Control": "private, no-store"})


def _with_friends(document: bytes) -> bytes:
    """Tell the page's header there is a Friends page, and how many requests wait.

    Written into the document, so that a page asks nothing for it. Without the
    attribute there is no Friends link: sharing is off, or no one is signed in.
    """
    state = friends.status(request_tenant_id())
    if not state["sharing"]:
        return document
    return document.replace(
        b'<div class="site"', b'<div class="site" data-friends="%d"' % state["waiting"], 1)


def create_router(static_dir: Path, db_path: str) -> APIRouter:
    """The last route: a page, a static file, or a JSON 404. It takes every
    path, so it is included after all the others."""
    router = APIRouter()
    assets = hasher_for(static_dir)
    get_conn = tenant_opener(db_path)

    def visitor(request: Request) -> bool:
        """An invite link opened without an account: no tenant is bound."""
        return request.scope.get("mtgc.visitor", False)

    def serve_invite(request: Request, path: str):
        token = path.removeprefix("/invite/")
        outside = visitor(request)
        me = None if outside else request_tenant_id()
        signed_in = me is not None or request.scope.get("mtgc.no_account", False)
        view = {**friends.open_invite(token, me, signed_in), "account": not outside}
        if me is not None:
            view["email"] = current_tenant().email
        html = _invite_document(static_dir, view)
        if outside:
            return send(request, _self_contained(static_dir, html).encode("utf-8"), _HTML,
                        CACHE_DOCUMENT)
        return send(request, assets.rewrite(_with_friends(html.encode("utf-8"))), _HTML,
                    CACHE_DOCUMENT)

    def serve_draft(request: Request):
        """/draft: nobody's data, only whether the reader is signed in."""
        outside = visitor(request)
        no_account = request.scope.get("mtgc.no_account", False)
        view = {"signed_in": not outside, "no_account": no_account}
        html = (static_dir / "draft.html").read_text(encoding="utf-8")
        html = html.replace("/*INIT_DATA*/", json.dumps(view))
        if outside:
            return send(request, _self_contained(static_dir, html).encode("utf-8"), _HTML,
                        CACHE_DOCUMENT)
        return send(request, assets.rewrite(_with_friends(html.encode("utf-8"))), _HTML,
                    CACHE_DOCUMENT)

    def first_login_redirect(path: str) -> str | None:
        """Where the first-login page sends a request for the page `path`, or None.

        An account that has not been shown the page is sent to it from every other
        page; one that has, or a site with no accounts, is sent away from it. The
        page itself records that it was shown, once it is visible.
        """
        welcome = path == "/welcome"
        if request_tenant_id() is None:
            return "/" if welcome else None
        shown = get_settings(get_conn).obj.get("first_login_shown") == "1"
        if welcome:
            return "/" if shown else None
        if shown:
            return None
        invite = INVITE_PATH.fullmatch(path)
        # The page offers the way back to the invite it was reached from.
        return f"/welcome?invite={invite[1]}" if invite and sharing_enabled() else "/welcome"

    def serve_static(request: Request, filename: str, *, page: bool = False):
        """Serve one file out of the static directory (de-l23 for the digest).

        `resolve` decides which file a URL names and whether the URL earned a
        promise; it answers None for a name that is not on disk *and* for a
        hashed URL whose digest no longer matches, both of which are the same
        404 to a client. Documents are rewritten on the way out so their asset
        references carry digests — see `static_assets.rewrite`.
        """
        asset = assets.resolve(filename)
        if asset is None:
            return _not_found(request)
        content = asset.path.read_bytes()
        content_type = _CONTENT_TYPES.get(asset.path.suffix, "application/octet-stream")
        if content_type == _HTML:
            content = assets.rewrite(_with_friends(content) if page else content)
        policy = CACHE_HASHED_ASSET if asset.content_addressed else CACHE_DOCUMENT
        return send(request, content, content_type, policy, ranges=True)

    def serve_page(request: Request, route: PageRoute):
        """One page from the route table (see cli/page_routes.py)."""
        if route.init_data is None:
            return serve_static(request, route.template, page=True)
        # /*INIT_DATA*/ is replaced by what the route reads, as the page is served.
        filepath = static_dir / route.template
        if not filepath.resolve().is_relative_to(static_dir.resolve()) or not filepath.is_file():
            return _not_found(request)
        html = filepath.read_text(encoding="utf-8")
        html = html.replace("/*INIT_DATA*/", json.dumps(route.init_data()))
        return send(request, assets.rewrite(_with_friends(html.encode("utf-8"))), _HTML,
                    CACHE_DOCUMENT)

    def pages(request: Request):
        if request.method == "HEAD":
            raise NotImplementedError("HEAD is not served")
        if request.method != "GET":
            return _not_found(request)
        path = _normalize_page_path(raw_path(request))
        page = match_page_route(path)
        if page is not None:
            invite = page.template == "invite.html"
            draft = page.template == "draft.html"
            if draft and not drafts_enabled():
                return _not_found(request)
            # A draft is never sent on: the page must first take it out of the address.
            elsewhere = (None if draft or invite and visitor(request)
                         else first_login_redirect(path))
            if elsewhere is not None:
                return RedirectResponse(elsewhere, 302, headers={"Cache-Control": CACHE_DOCUMENT})
            if draft:
                return serve_draft(request)
            return serve_invite(request, path) if invite else serve_page(request, page)
        if path.startswith("/static/"):
            return serve_static(request, path[len("/static/"):])
        return _not_found(request)

    router.add_route("/{path:path}", pages, methods=_METHODS, include_in_schema=False)
    return router
