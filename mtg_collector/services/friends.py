"""Friends: invite, ask, allow and switch off, as the routes and the tools do it.

`may_see` is the one rule for whether a person may see another's cards; a page
that shows someone else's cards asks it on every request. Every other function
refuses while sharing is off.

`me` is the caller's account database_id. The other person in any call is named
by theirs. A request carries the email its asker was signed in with.
"""

from __future__ import annotations

import contextlib
import os
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from mtg_collector.access import sharing_enabled
from mtg_collector.db import registry, sharing

OFF = "Sharing is turned off at the moment."
#: How long after an Ignore the asker may ask once more.
ASK_AGAIN_AFTER = timedelta(days=30)


class FriendsRefused(Exception):
    """The answer is no. `status` is the HTTP status; `data` goes beside the sentence."""

    def __init__(self, message: str, status: int = 409, data: dict | None = None):
        super().__init__(message)
        self.status = status
        self.data = data or {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def require_sharing() -> None:
    if not sharing_enabled():
        raise FriendsRefused(OFF, 403)


@dataclass
class _Files:
    accounts: object  # the registry
    rows: object      # sharing.sqlite

    def active(self, database_id: str) -> bool:
        row = self.accounts.execute(
            "SELECT * FROM user WHERE database_id = ?", (database_id,)).fetchone()
        return row is not None and registry.state(row) == "active"

    def name(self, database_id: str) -> str | None:
        return registry.get_name(self.accounts, database_id)

    def sees(self, viewer: str, owner: str) -> bool:
        row = sharing.permission(self.rows, owner, viewer)
        return bool(row and row["allowed"]) and self.active(owner) and self.active(viewer)

    def may_ask(self, asker: str, owner: str) -> bool:
        """False while a request stands, and after an Ignore until it may be made again."""
        row = sharing.request(self.rows, asker, owner)
        if row is None:
            return True
        if row["asked_at"] or row["ignores"] > 1:
            return False
        return (not row["ignores"]
                or _now() - datetime.fromisoformat(row["ignored_at"]) >= ASK_AGAIN_AFTER)


@contextlib.contextmanager
def _files():
    with contextlib.closing(registry.open_registry(create=False)) as accounts:
        with contextlib.closing(sharing.open_sharing()) as rows:
            yield _Files(accounts, rows)


def may_see(viewer: str, owner: str) -> bool:
    """Whether `viewer` may see `owner`'s cards, now."""
    if not sharing_enabled():
        return False
    with _files() as f:
        return f.sees(viewer, owner)


def seen_by(me: str) -> list[dict]:
    """The people whose cards `me` may see now, by name, each with whether their
    cards are being copied at all."""
    require_sharing()
    with _files() as f:
        copied = sharing.copied(f.rows)
        people = [{"id": other, "name": f.name(other), "copied": other in copied}
                  for other in sharing.linked(f.rows, me) if f.sees(me, other)]
    return sorted(people, key=lambda p: ((p["name"] or "").lower(), p["id"]))


def own(me: str) -> list[dict]:
    """`me` as `seen_by` gives a person, for what friends see."""
    require_sharing()
    with _files() as f:
        return [{"id": me, "name": f.name(me), "copied": me in sharing.copied(f.rows)}]


def _require_name(f: _Files, me: str) -> None:
    if f.name(me) is None:
        raise FriendsRefused("Choose a name first.", data={"need_name": True})


def link_address(token: str) -> str:
    """The invite link: whole where the site knows its own address, else its path."""
    path = f"/invite/{token}"
    resource = os.environ.get("MTGC_MCP_RESOURCE", "").strip()
    if not resource:
        return path
    parts = urllib.parse.urlsplit(resource)
    return f"{parts.scheme}://{parts.netloc}{path}"


def status(me: str | None) -> dict:
    """What every page's header shows: is there a Friends page, and does anyone wait."""
    if me is None or not sharing_enabled():
        return {"sharing": False, "waiting": 0}
    with _files() as f:
        return {"sharing": True,
                "waiting": sum(f.active(r["asker"]) for r in sharing.requests_to(f.rows, me))}


def overview(me: str) -> dict:
    """The requests waiting for `me`, and `me`'s friends."""
    require_sharing()
    with _files() as f:
        requests = [{"id": r["asker"], "name": f.name(r["asker"]), "email": r["email"],
                     "you_see": f.sees(me, r["asker"])}
                    for r in sharing.requests_to(f.rows, me) if f.active(r["asker"])]
        friends = []
        for other in sharing.linked(f.rows, me):
            if not f.active(other):
                continue
            you_see = f.sees(me, other)
            friends.append({"id": other, "name": f.name(other), "you_see": you_see,
                            "sees_yours": f.sees(other, me),
                            "asked": not you_see and not f.may_ask(me, other)})
        friends.sort(key=lambda p: ((p["name"] or "").lower(), p["id"]))
        return {"name": f.name(me), "requests": requests, "friends": friends}


def invite_link(me: str) -> dict:
    """`me`'s working invite link, made the first time. It needs a name."""
    require_sharing()
    with _files() as f:
        _require_name(f, me)
        token = sharing.current_token(f.rows, me)
    return {"token": token, "url": link_address(token)}


def replace_invite_link(me: str) -> dict:
    require_sharing()
    with _files() as f:
        _require_name(f, me)
        token = sharing.replace_token(f.rows, me)
    return {"token": token, "url": link_address(token)}


def _says(state: str, name: str | None) -> str | None:
    """What the invite link reads. None for "ask", which is a form."""
    who = name or "this person"
    return {
        "off": OFF,
        "signed_out": "You have been invited to deckdumpster. Sign in, or ask the person who "
                      "sent this for an account.",
        "replaced": f"This link has been replaced. Ask {who} for the new one.",
        "no_account": f"{name or 'This person'} invited you to deckdumpster. You need an account "
                      f"first; ask {who} for one.",
        "broken": "This link does not work. Ask the person who sent it for a new one.",
        "you": "This is your own invite link. Post it where your friends will see it.",
        "friend": f"You already see {who}'s cards.",
        "asked": f"You have asked {who}. The cards appear in Friends once "
                 f"{who} allows it.",
        "ask": None,
    }[state]


def _view(state: str, name: str | None = None, **more) -> dict:
    return {"state": state, "name": name, "message": _says(state, name), **more}


def open_invite(token: str, me: str | None, signed_in: bool) -> dict:
    """What the link reads to whoever opens it. `me` is None for someone with no
    account here, signed in or not. The first case that fits wins."""
    if not sharing_enabled():
        return _view("off")
    # Before anything is opened: this case names nobody and looks nothing up.
    if not signed_in:
        return _view("signed_out")
    with _files() as f:
        link = sharing.invite(f.rows, token)
        if link is None or not f.active(link["owner"]):
            return _view("broken")
        owner = link["owner"]
        name = f.name(owner)
        if link["replaced_at"]:
            return _view("replaced", name)
        if me is None:
            return _view("no_account", name)
        if me == owner:
            return _view("you", name)
        if f.sees(me, owner):
            return _view("friend", name)
        if not f.may_ask(me, owner):
            return _view("asked", name)
        return _view("ask", name, your_name=f.name(me))


def _ask(f: _Files, me: str, owner: str, email: str) -> None:
    sharing.put_request(f.rows, me, owner, email, _now().isoformat())


def ask_by_link(me: str, email: str, token: str, share_back: bool = False) -> dict:
    """Ask to see the cards of whoever made the link. `share_back` lets them see
    `me`'s from now, whatever they answer. Returns what the link reads after."""
    require_sharing()
    view = open_invite(token, me, signed_in=True)
    if view["state"] != "ask":
        return view
    with _files() as f:
        _require_name(f, me)
        owner = sharing.invite(f.rows, token)["owner"]
        with sharing.writing(f.rows):
            if f.may_ask(me, owner):
                _ask(f, me, owner, email)
                if share_back:
                    sharing.set_permission(f.rows, me, owner, True)
    return open_invite(token, me, signed_in=True)


def _require_friend(f: _Files, me: str, other: str) -> None:
    if other not in sharing.linked(f.rows, me) or not f.active(other):
        raise FriendsRefused("That person is not in your friends.", 404)


def ask_friend(me: str, email: str, other: str) -> dict:
    """"Ask to see theirs", of someone already in the Friends list."""
    require_sharing()
    with _files() as f:
        _require_name(f, me)
        with sharing.writing(f.rows):
            _require_friend(f, me, other)
            if not f.sees(me, other) and f.may_ask(me, other):
                _ask(f, me, other, email)
    return overview(me)


def _require_request(f: _Files, me: str, asker: str) -> None:
    row = sharing.request(f.rows, asker, me)
    if row is None or not row["asked_at"] or not f.active(asker):
        raise FriendsRefused("There is no such request.", 404)


def allow(me: str, asker: str) -> dict:
    """Let the asker see `me`'s cards. The other direction is not touched."""
    require_sharing()
    with _files() as f:
        with sharing.writing(f.rows):
            _require_request(f, me, asker)
            sharing.set_permission(f.rows, me, asker, True)
            sharing.answer_request(f.rows, asker, me)
    return overview(me)


def ignore(me: str, asker: str) -> dict:
    """Set the request aside. The asker is told nothing."""
    require_sharing()
    with _files() as f:
        with sharing.writing(f.rows):
            _require_request(f, me, asker)
            sharing.ignore_request(f.rows, asker, me, _now().isoformat())
    return overview(me)


def set_sees_yours(me: str, friend: str, sees: bool) -> dict:
    """The one switch a friend has: whether they see `me`'s cards."""
    require_sharing()
    with _files() as f:
        with sharing.writing(f.rows):
            _require_friend(f, me, friend)
            sharing.set_permission(f.rows, me, friend, sees)
            if sees:
                sharing.answer_request(f.rows, friend, me)
    return overview(me)


def remove(me: str, friend: str) -> dict:
    """End it both ways."""
    require_sharing()
    with _files() as f:
        with sharing.writing(f.rows):
            _require_friend(f, me, friend)
            sharing.unlink(f.rows, me, friend)
    return overview(me)
