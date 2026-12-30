"""Friends: what /friends and an invite link do (services/friends.py)."""

from __future__ import annotations

from mtg_collector.mcp_server import _STRING, Refusal, ToolSpec, _object, _Tenant
from mtg_collector.services import friends
from mtg_collector.tenancy.context import current_tenant

_PERSON = _object({"id": _STRING}, ("id",))


def _tool(call):
    """`call(me, args)` for the calling account, a refusal as the tool's."""
    def handler(tenant: _Tenant, args: dict) -> dict:
        try:
            if tenant.tenant_id is None:
                friends.require_sharing()
            return call(tenant.tenant_id, args)
        except friends.FriendsRefused as e:
            raise Refusal(str(e), e.data or None) from None

    return handler


def _open(me: str, args: dict) -> dict:
    friends.require_sharing()
    return friends.open_invite(args["token"], me, signed_in=True)


def _ask(me: str, args: dict) -> dict:
    email = current_tenant().email or ""
    if ("token" in args) == ("id" in args):
        raise friends.FriendsRefused("Give a link's token, or a friend's id.", 400)
    if "token" in args:
        return friends.ask_by_link(me, email, args["token"], args.get("share_back", False))
    return friends.ask_friend(me, email, args["id"])


TOOLS = [
    ToolSpec(
        "get_friends",
        "Who is asking to see your cards (name and sign-in email), and your friends: whether "
        "you see theirs (you_see), whether they see yours (sees_yours), and whether your "
        "request to see theirs stands (asked).",
        _object(),
        _tool(lambda me, args: friends.overview(me)),
    ),
    ToolSpec(
        "invite_link",
        "Your invite link, made the first time. Post it where friends will see it: it shows "
        "nobody your cards, it only lets people ask. Needs a name (set_name). url is only the "
        "site's path where the site does not know its own address.",
        _object(),
        _tool(lambda me, args: friends.invite_link(me)),
    ),
    ToolSpec(
        "replace_invite_link",
        "Make a new invite link; the old one stops working. Friends and waiting requests stay.",
        _object(),
        _tool(lambda me, args: friends.replace_invite_link(me)),
    ),
    ToolSpec(
        "open_invite",
        "What someone's invite link reads to you. token is the last part of the link. state "
        "\"ask\" means ask_friend would send a request.",
        _object({"token": _STRING}, ("token",)),
        _tool(_open),
    ),
    ToolSpec(
        "ask_friend",
        "Ask to see someone's cards: by the token of their invite link, or by the id of "
        "someone already in get_friends. They see your name and sign-in email. With a token, "
        "share_back true lets them see your cards from now, whatever they answer; ask the "
        "person you act for before setting it.",
        _object({"token": _STRING, "id": _STRING, "share_back": {"type": "boolean"}}),
        _tool(_ask),
    ),
    ToolSpec(
        "allow_friend",
        "Allow a request: that person sees your cards. You do not see theirs by this.",
        _PERSON,
        _tool(lambda me, args: friends.allow(me, args["id"])),
    ),
    ToolSpec(
        "ignore_friend_request",
        "Set a request aside. The person is told nothing, and may ask once more after 30 days.",
        _PERSON,
        _tool(lambda me, args: friends.ignore(me, args["id"])),
    ),
    ToolSpec(
        "set_friend_sees",
        "Switch on or off whether a friend sees your cards.",
        _object({"id": _STRING, "sees_yours": {"type": "boolean"}}, ("id", "sees_yours")),
        _tool(lambda me, args: friends.set_sees_yours(me, args["id"], args["sees_yours"])),
    ),
    ToolSpec(
        "remove_friend",
        "End it both ways: neither sees the other's cards.",
        _PERSON,
        _tool(lambda me, args: friends.remove(me, args["id"])),
    ),
]
