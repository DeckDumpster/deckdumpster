"""`/api/friends` and `/api/invite`: the routes over `services/friends.py` and
`services/friends_cards.py`."""

from __future__ import annotations

import contextlib

from fastapi import APIRouter, Request

from mtg_collector.native_reply import (
    Json,
    params,
    request_tenant_id,
    respond,
    respond_to_body,
    tenant_opener,
)
from mtg_collector.services import friends, friends_cards
from mtg_collector.tenancy.context import current_tenant


def _answer(call) -> Json:
    """`call(me)` for the requesting account, a refusal as its status and sentence."""
    me = request_tenant_id()
    try:
        # A site without accounts has sharing off, and every call below refuses it.
        if me is None:
            friends.require_sharing()
        return Json(call(me))
    except friends.FriendsRefused as e:
        return Json({"error": str(e), **e.data}, e.status)


def _ask(me: str, data: dict) -> dict:
    email = current_tenant().email or ""
    token, friend = data.get("token"), data.get("id")
    share_back = data.get("share_back", False)
    if isinstance(token, str) and friend is None and isinstance(share_back, bool):
        return friends.ask_by_link(me, email, token, share_back)
    if isinstance(friend, str) and token is None:
        return friends.ask_friend(me, email, friend)
    raise friends.FriendsRefused("Give a link's token, or a friend's id.", 400)


def _switch(me: str, friend: str, data: dict) -> dict:
    sees = data.get("sees_yours")
    if not isinstance(sees, bool):
        raise friends.FriendsRefused("sees_yours is true or false.", 400)
    return friends.set_sees_yours(me, friend, sees)


def _int(query: dict, name: str) -> int:
    value = query.get(name, "0")
    if not value.isascii() or not value.isdigit() or len(value) > 9:
        raise friends.FriendsRefused(f"{name} is a whole number.", 400)
    return int(value)


def _read_cards(get_conn, me: str, query: dict) -> dict:
    friends.require_sharing()
    with contextlib.closing(get_conn()) as conn:
        return friends_cards.cards(
            conn, me, q=query.get("q", ""), sort=query.get("sort", "name"),
            friend=query.get("friend"), mine=query.get("mine") == "1",
            finish=query.get("finish"), condition=query.get("condition"),
            language=query.get("language"), min_free=_int(query, "min_free"),
            offset=_int(query, "offset"))


def _read_options(get_conn, me: str, query: dict) -> dict:
    friends.require_sharing()
    with contextlib.closing(get_conn()) as conn:
        return friends_cards.options(conn, me, mine=query.get("mine") == "1")


def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    def one(request: Request) -> dict:
        return {name: values[0] for name, values in params(request).items()}

    @router.get("/api/friends/cards")
    def cards(request: Request):
        query = one(request)
        return respond(request, _answer(lambda me: _read_cards(get_conn, me, query)))

    @router.get("/api/friends/cards/options")
    def options(request: Request):
        query = one(request)
        return respond(request, _answer(lambda me: _read_options(get_conn, me, query)))

    @router.get("/api/friends")
    def overview(request: Request):
        return respond(request, _answer(friends.overview))

    @router.get("/api/invite/{token}")
    def invite(request: Request, token: str):
        def read(me):
            friends.require_sharing()
            return friends.open_invite(token, me, signed_in=True)

        return respond(request, _answer(read))

    @router.post("/api/friends/link")
    def link(request: Request):
        return respond(request, _answer(friends.invite_link))

    @router.post("/api/friends/link/replace")
    def replace(request: Request):
        return respond(request, _answer(friends.replace_invite_link))

    @router.post("/api/friends/ask")
    async def ask(request: Request):
        return await respond_to_body(request, lambda data: _answer(lambda me: _ask(me, data)))

    @router.post("/api/friends/{friend}/allow")
    def allow(request: Request, friend: str):
        return respond(request, _answer(lambda me: friends.allow(me, friend)))

    @router.post("/api/friends/{friend}/ignore")
    def ignore(request: Request, friend: str):
        return respond(request, _answer(lambda me: friends.ignore(me, friend)))

    @router.put("/api/friends/{friend}")
    async def switch(request: Request, friend: str):
        return await respond_to_body(
            request, lambda data: _answer(lambda me: _switch(me, friend, data)))

    @router.delete("/api/friends/{friend}")
    def remove(request: Request, friend: str):
        return respond(request, _answer(lambda me: friends.remove(me, friend)))

    return router
