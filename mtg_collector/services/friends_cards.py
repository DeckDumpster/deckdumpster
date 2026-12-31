"""Friends' cards: what the Friends page, the card page, the deck builder and their
MCP tools read. Who is seen is asked of `services/friends.py` on every call."""

from __future__ import annotations

from mtg_collector.access import sharing_enabled
from mtg_collector.db import friends_cards
from mtg_collector.db.card_rules import with_rules
from mtg_collector.db.enrich import first_price_source
from mtg_collector.search import SearchError
from mtg_collector.services import friends
from mtg_collector.utils import CONDITIONS


def _people(me: str, mine: bool) -> list[dict]:
    return friends.own(me) if mine else friends.seen_by(me)


def _source(conn, me: str, mine: bool) -> str | None:
    """Where the cards are read from: `me`'s own file for what friends see, else
    `me`'s file of friends' cards, and None while there is none."""
    if mine:
        return friends_cards.show_own(conn, me)
    return friends_cards.COPIES if friends_cards.attach(conn, me) else None


def _one(people: list[dict], friend: str | None) -> list[dict]:
    if friend is None:
        return people
    chosen = [p for p in people if p["id"] == friend]
    if not chosen:
        raise friends.FriendsRefused(
            "That person's cards are not shown to you.", 404, data={"gone": True})
    return chosen


def cards(conn, me: str, *, q: str = "", sort: str = "name", friend: str | None = None,
          mine: bool = False, finish: str | None = None, condition: str | None = None,
          language: str | None = None, min_free: int = 0, offset: int = 0) -> dict:
    """One page of the cards `me` may see, or with `mine` of the ones friends see
    of `me`. `conn` is `me`'s own, and is read in one transaction."""
    people = _people(me, mine)
    if sort not in friends_cards.SORTS:
        raise friends.FriendsRefused("Sort by name or price.", 400)
    if min_free < 0 or offset < 0:
        raise friends.FriendsRefused("min_free and offset are not negative.", 400)
    try:
        search = friends_cards.compile_search(q)
    except SearchError as e:
        raise friends.FriendsRefused(str(e), 400) from None
    chosen = _one(people, friend)
    sort = search.sort or sort
    # Price starts high to low, name A to Z; direction: turns either.
    descending = (search.direction or ("desc" if sort == "price" else "asc")) == "desc"
    filters = friends_cards.Filters(finish, condition, language, min_free)

    source = _source(conn, me, mine)
    conn.execute("BEGIN")
    # Your own file is all there; a friend's cards may still be on their way.
    complete = {me} if mine else friends_cards.complete(conn) if source else set()
    owners = [p["id"] for p in chosen]
    found, more = [], False
    if source and owners:
        price = "price_ck" if first_price_source(conn) == "ck" else "price_tcg"
        sql, params = friends_cards.page_query(
            conn, owners, search, filters, sort=sort, descending=descending, price=price,
            limit=friends_cards.PAGE_SIZE + 1, offset=offset, source=source)
        ids = [r[0] for r in conn.execute(sql, params)]
        more = len(ids) > friends_cards.PAGE_SIZE
        ids = ids[:friends_cards.PAGE_SIZE]
        found = with_rules(conn, friends_cards.printings(conn, ids, price))
        under = friends_cards.lines(conn, ids, owners, filters, source)
        names = {p["id"]: p["name"] for p in chosen}
        for card in found:
            card["owners"] = sorted(
                ({**line, "name": names[line["owner"]]} for line in under[card["printing_id"]]),
                key=lambda line: ((line["name"] or "").lower(), line["owner"], line["finish"],
                                  line["condition"], line["language"]))
    conn.rollback()
    return {
        "friends": [{"id": p["id"], "name": p["name"],
                     "state": "ready" if p["id"] in complete else "copying"}
                    for p in people],
        "sort": sort,
        "cards": found,
        "more": more,
    }


def holders(conn, me: str | None, oracle_ids: list[str]) -> dict[str, list[dict]]:
    """{oracle_id: the friends who have that card, by name, each with `count` and
    `free`}. A card no friend has is left out, and so is a friend whose cards are
    not all here yet. Empty, and nothing of a friend's read, with sharing off or
    no friend to see. `me` is None on a site without accounts; `conn` is `me`'s own."""
    if me is None or not sharing_enabled():
        return {}
    people = friends.seen_by(me)
    if not people or not oracle_ids or not friends_cards.attach(conn, me):
        return {}
    here = friends_cards.complete(conn)
    names = {p["id"]: p["name"] for p in people if p["id"] in here}
    sql, params = friends_cards.holders_query(oracle_ids, list(names))
    found: dict[str, list[dict]] = {}
    for row in conn.execute(sql, params):
        found.setdefault(row["oracle_id"], []).append(
            {"id": row["owner"], "name": names[row["owner"]],
             "count": row["count"], "free": row["free"]})
    for of_card in found.values():
        of_card.sort(key=lambda f: ((f["name"] or "").lower(), f["id"]))
    return found


def mark(conn, me: str | None, rows: list[dict]) -> None:
    """Give each row (with its `oracle_id`) `friends`, its `holders`. A row no
    friend has gets no key, so that without friends every read is as it was."""
    found = holders(conn, me, [row["oracle_id"] for row in rows])
    for row in rows:
        if row["oracle_id"] in found:
            row["friends"] = found[row["oracle_id"]]


def options(conn, me: str, *, mine: bool = False) -> dict:
    """What the filters can be set to."""
    owners = [p["id"] for p in _people(me, mine)]
    source = _source(conn, me, mine)
    if source is None:
        return {"finishes": [], "languages": [], "conditions": list(CONDITIONS)}
    return friends_cards.options(conn, owners, source)
