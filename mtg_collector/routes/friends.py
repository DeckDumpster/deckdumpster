"""`/api/friends` and `/api/invite`: the routes over `services/friends.py`."""

from __future__ import annotations

from fastapi import APIRouter, Request

from mtg_collector.native_reply import Json, request_tenant_id, respond, respond_to_body
from mtg_collector.services import friends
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


def create_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/friends/status")
    def status(request: Request):
        return respond(request, Json(friends.status(request_tenant_id())))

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
