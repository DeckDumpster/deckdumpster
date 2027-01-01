"""Friends' cards: what the Friends page, the card page, the deck builder and their
MCP tools read. Who is seen is asked of `services/friends.py` on every call."""

from __future__ import annotations

import json

from mtg_collector.access import sharing_enabled
from mtg_collector.db import friends_cards
from mtg_collector.db.card_rules import with_rules
from mtg_collector.db.enrich import first_price_source, printing_price_column
from mtg_collector.search import SearchError
from mtg_collector.search.compiler import CompiledQuery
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
        price = printing_price_column(first_price_source(conn))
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


#: The person's own cards, in a search that reads friends' beside them. ``m`` is
#: no alias of the search's own copies.
_OWN = ("EXISTS (SELECT 1 FROM collection m WHERE m.printing_id = p.printing_id"
        " AND +m.status IN ('owned', 'ordered'))")


class CollectionSearch:
    """What one search of `me`'s own collection reads of friends' cards. `conn` is
    `me`'s; `me` is None on a site without accounts.

    Nothing is read until it is asked for. From then on `conn` is in one
    transaction, so that the search's statements see the same cards. A friend
    whose cards are not all here yet is left out, so that no count is too low.
    """

    def __init__(self, conn, me: str | None):
        self.conn = conn
        self.me = me
        self._people: list[dict] | None = None
        self._complete: set[str] = set()
        self._clauses: dict[str, tuple] = {}

    def people(self) -> list[dict]:
        """The people `me` may see now; refuses while sharing is off."""
        if self._people is None:
            friends.require_sharing()
            self._people = friends.seen_by(self.me)
            attached = bool(self._people) and friends_cards.attach(self.conn, self.me)
            self.conn.execute("BEGIN")
            self._complete = friends_cards.complete(self.conn) if attached else set()
        return self._people

    def _ready(self) -> list[dict]:
        people = self.people()
        return [p for p in people if p["id"] in self._complete]

    def _named(self, name: str) -> dict:
        for person in self.people():
            if (person["name"] or "").casefold() == name.casefold():
                return person
        raise friends.FriendsRefused(f"No friend named {name} shows you their cards.", 400)

    def clause(self, name: str) -> tuple[str, list, bool]:
        """friend:<name>, or friend:any: (sql, params, narrow) over printing ``p``."""
        key = name.casefold()
        if key not in self._clauses:
            self._clauses[key] = self._clause(name)
        return self._clauses[key]

    def _clause(self, name: str) -> tuple[str, list, bool]:
        if name.casefold() == "any":
            owners = self._ready()
        else:
            person = self._named(name)
            if person["id"] not in self._complete:
                raise friends.FriendsRefused(f"{person['name']}'s cards are still copying.", 400)
            owners = [person]
        return friends_cards.held_clause(self.conn, [p["id"] for p in owners])

    def start_from(self, name: str, compiled: CompiledQuery) -> list[str] | None:
        """For a search every match of which passes friend:<name>: that friend's
        printings, where the search is to start from them. None for friend:any,
        which is over everyone."""
        if name.casefold() == "any":
            return None
        price = printing_price_column(first_price_source(self.conn))
        rest = friends_cards.Search(compiled.unfriended_sql, compiled.unfriended_params,
                                    compiled.card_where_sql, compiled.card_params)
        return friends_cards.fewer_than_matches(self.conn, self._named(name)["id"], rest, price)

    def own_and_friends(self) -> tuple[str, list, bool]:
        """(sql, params, narrow): "`me` or a friend holds printing ``p``"."""
        owners = [p["id"] for p in self._ready()]
        sql, params, narrow = friends_cards.held_clause(self.conn, owners)
        if not narrow:
            return f"({_OWN} OR {sql})", params, False
        held = friends_cards.held_printings(self.conn, owners) if owners else []
        held += [r[0] for r in self.conn.execute(
            "SELECT DISTINCT printing_id FROM collection WHERE status IN ('owned', 'ordered')")]
        return "p.printing_id IN (SELECT value FROM json_each(?))", [json.dumps(held)], True

    def marked_owners(self, names: list[str]) -> list[str]:
        """The friends a row's mark counts. `names` are the friend: values the
        search asks for: where it names people, only they are counted. Nobody
        while sharing is off, and never one whose cards are still copying."""
        if self.me is None or not sharing_enabled():
            return []
        ready = self._ready()
        if names and not any(n.casefold() == "any" for n in names):
            wanted = {self._named(n)["id"] for n in names}
            ready = [p for p in ready if p["id"] in wanted]
        return [p["id"] for p in ready]

    def held_test(self, owners: list[str]) -> str:
        """"One of `owners` holds printing ``p``", with no values to bind."""
        return friends_cards.held_test(owners)

    def held_by(self, owners: list[str]) -> tuple[str, list, bool]:
        """The same as (sql, params, narrow), narrow where the printings are
        few enough to start from."""
        return friends_cards.held_clause(self.conn, owners)

    def marks(self, printing_ids: list[str], names: list[str]) -> dict[str, list[dict]]:
        """{printing_id: [{name, count, free}]} for the friends who hold each
        printing. Who is counted is `marked_owners(names)`."""
        owners = self.marked_owners(names) if printing_ids else []
        if not owners:
            return {}
        ready = [p for p in self._ready() if p["id"] in owners]
        lines = friends_cards.lines(self.conn, printing_ids, owners, friends_cards.Filters())
        marks = {}
        for printing_id, under in lines.items():
            held = [
                {"name": person["name"],
                 "count": sum(x["count"] for x in under if x["owner"] == person["id"]),
                 "free": sum(x["free"] for x in under if x["owner"] == person["id"])}
                for person in ready if any(x["owner"] == person["id"] for x in under)
            ]
            if held:
                marks[printing_id] = held
        return marks


def friend_names(me: str | None) -> list[str]:
    """The names friend: takes: of the people `me` may see now."""
    if me is None or not sharing_enabled():
        return []
    return [p["name"] for p in friends.seen_by(me) if p["name"]]


def options(conn, me: str, *, mine: bool = False) -> dict:
    """What the filters can be set to."""
    owners = [p["id"] for p in _people(me, mine)]
    source = _source(conn, me, mine)
    if source is None:
        return {"finishes": [], "languages": [], "conditions": list(CONDITIONS)}
    return friends_cards.options(conn, owners, source)
