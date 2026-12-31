"""Friends: what /friends and an invite link do (services/friends.py and
services/friends_cards.py)."""

from __future__ import annotations

import contextlib

from mtg_collector.db.friends_cards import PAGE_SIZE, SORTS
from mtg_collector.mcp_server import _STRING, Refusal, ToolSpec, _object, _Tenant
from mtg_collector.services import friends, friends_cards
from mtg_collector.tenancy.context import current_tenant
from mtg_collector.utils import CONDITIONS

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


def _cards(tenant: _Tenant, args: dict) -> dict:
    def read(me, args):
        friends.require_sharing()
        with contextlib.closing(tenant.database()) as conn:
            return friends_cards.cards(conn, me, **args)

    return _tool(read)(tenant, args)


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
        "search_friends_cards",
        "Search the cards of the friends who let you see theirs: one card for each printing, "
        f"{PAGE_SIZE} a call (offset for the next ones, while more is true), with price, and "
        "under owners one line for each friend, finish, condition and language: count, how many "
        "are free (owned, not listed, in no deck, cube, binder or box) and how many are listed. "
        "q is search_cards' query syntax, over what is on the card only; status:, added:, deck:, "
        "binder:, box:, cube: and the is: flags about a copy are refused, and order: takes name "
        "or price. sort is name (A to Z) or price (high to low); direction: in q turns either. "
        "friend keeps to one friend, by the id in friends. finish (nonfoil, foil, etched or "
        "proxy), condition, language and min_free (one friend has at least this many free of the "
        "printing) narrow the lines. mine true shows your own cards as friends see them. A "
        "friend's state is ready, copying (not all here yet) or none (no cards here yet).",
        _object({"q": _STRING, "sort": {"type": "string", "enum": list(SORTS)},
                 "friend": _STRING, "mine": {"type": "boolean"}, "finish": _STRING,
                 "condition": {"type": "string", "enum": list(CONDITIONS)},
                 "language": _STRING,
                 "min_free": {"type": "integer", "minimum": 0, "maximum": 999999999},
                 "offset": {"type": "integer", "minimum": 0, "maximum": 999999999}}),
        _cards,
    ),
    ToolSpec(
        "remove_friend",
        "End it both ways: neither sees the other's cards.",
        _PERSON,
        _tool(lambda me, args: friends.remove(me, args["id"])),
    ),
]
