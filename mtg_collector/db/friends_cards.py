"""Reading a person's file of friends' cards (db/friends_copy.py): one line a
printing, with its owners' lines under it.

The connection is the viewer's own, which reads the card catalogue; their copy
file is attached to it as ``friends``, read-only, the materializer being its only
writer. What friends see of the viewer is read from the viewer's own file, through
views in the copy's shape (`show_own`): each query takes its `source`, the prefix
of the tables it reads. Who may be seen is not decided here: every query takes the owners, from
``services/friends.py``.

A page is found in one of two ways. A broad search walks the index of its order
and stops at the last row, with every part of the order in one direction; a
narrow one starts from the matching cards, or from the matching copies, and
sorts them.

Finding who has several of a printing free, and what the menus offer, means
reading every copy, so both are read in parts at once (`_apart`).
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import quote

from mtg_collector.db import friends_copy
from mtg_collector.search import PRICE_EXPR, SearchError, compile_query, parse_query
from mtg_collector.search.ast_nodes import AndNode, ComparisonNode, NotNode, OrNode
from mtg_collector.search.compiler import CompiledQuery, reads_a_copy
from mtg_collector.tenancy import paths
from mtg_collector.utils import CONDITIONS

#: A search or a filter matching more than this many is broad.
WALK_ABOVE = 5_000
PAGE_SIZE = 100
SORTS = ("name", "price")
#: How many parts of the copy file are read at once.
PARTS = 4
#: The tables of the viewer's copy file, and the viewer's own cards in that shape.
COPIES = "friends."
MINE = "temp.mine_"

#: FREE_COPY_SQL (db/models.py) over one owner's copy ``h`` in a copy file, where
#: only owned and listed cards travel and a binder or box is one flag.
LOOSE_SQL = "h.listed = 0 AND h.stowed = 0"
FREE_SQL = (
    f"{LOOSE_SQL}"
    " AND NOT EXISTS (SELECT 1 FROM friends.deck_cards x"
    " WHERE x.owner = h.owner AND x.copy_id = h.id)"
    " AND NOT EXISTS (SELECT 1 FROM friends.cube_copies x"
    " WHERE x.owner = h.owner AND x.collection_id = h.id)"
)

_IN = "IN (SELECT value FROM json_each(?))"


def _free(source: str) -> str:
    """FREE_SQL over `source`."""
    return FREE_SQL.replace(COPIES, source)

#: The finishes and languages of some owners' copies, from their rows alone.
_MENU_SQL = (
    "SELECT DISTINCT finish, language FROM friends.collection NOT INDEXED"
    f" WHERE owner {_IN}"
)


@dataclass
class Filters:
    """What narrows the owners' lines. ``min_free`` of 0 is every copy."""

    finish: str | None = None
    condition: str | None = None
    language: str | None = None
    min_free: int = 0


@dataclass
class Search:
    """A search box's text, compiled for friends' cards."""

    where: str = "1=1"
    params: list = field(default_factory=list)
    card_where: str = ""
    card_params: list = field(default_factory=list)
    sort: str | None = None
    direction: str | None = None


def _comparisons(node):
    if isinstance(node, ComparisonNode):
        yield node
    elif isinstance(node, (AndNode, OrNode)):
        for child in node.children:
            yield from _comparisons(child)
    elif isinstance(node, NotNode):
        yield from _comparisons(node.child)


def compile_search(q: str) -> Search:
    """Raises SearchError for a bad query, and for one that asks about anything
    of the owner's own."""
    if not q.strip():
        return Search()
    ast = parse_query(q)
    for node in _comparisons(ast):
        if node.keyword in ("order", "direction"):
            continue
        if reads_a_copy(node):
            word = {"is_flag": "is:", "not_flag": "not:"}.get(node.keyword)
            term = f"{word}{node.value}" if word else f"{node.keyword}:"
            raise SearchError(
                f"Friends' cards can't be searched by {term}. That is the owner's own business; "
                "search by what is on the card.")
    compiled: CompiledQuery = compile_query(ast)
    if compiled.order_by not in (None, *SORTS):
        raise SearchError("Friends' cards sort by name or price only.")
    return Search(compiled.where_sql, list(compiled.params), compiled.card_where_sql,
                  list(compiled.card_params), compiled.order_by, compiled.order_dir)


def attach(conn, viewer: str) -> bool:
    """Attach `viewer`'s copy file as ``friends``. False while there is none."""
    path = friends_copy.copies_dir() / f"{viewer}.sqlite"
    if not path.exists():
        return False
    conn.execute("ATTACH DATABASE ? AS friends", (f"file:{quote(str(path))}?mode=ro",))
    # The program makes the file first and its tables, all at once, after.
    return conn.execute(
        "SELECT 1 FROM friends.sqlite_master WHERE name = 'materializer_progress'"
    ).fetchone() is not None


def show_own(conn, me: str) -> str:
    """Make views of `me`'s own file that hold what a friend's copy of it would,
    from the same declaration, and give their prefix. Nothing is copied."""
    me = paths.validate_database_id(me)
    for table in friends_copy.declaration()["view"][0]["table"]:
        columns = [f"'{me}' AS owner", f'r."{table["key"]}" AS "{table["key"]}"']
        columns += [f'({sql}) AS "{name}"' for name, sql in table.get("values", {}).items()]
        # The + keeps the planner off the index by status, onto the one by printing or copy.
        conn.execute(
            f'CREATE TEMP VIEW "mine_{table["name"]}" AS SELECT {", ".join(columns)}'
            f' FROM main."{table["name"]}" AS r WHERE +({table.get("where", "1")})')
    return MINE


def complete(conn) -> set[str]:
    """The owners whose cards are all in the attached file."""
    return {r[0] for r in conn.execute(
        "SELECT owner FROM friends.materializer_progress WHERE print != ''")}


def _copy_clauses(filters: Filters) -> tuple[list[str], list]:
    """The clauses of `filters` over a copy ``h``, apart from "free"."""
    clauses, params = [], []
    for column in ("finish", "condition", "language"):
        if (value := getattr(filters, column)) is not None:
            clauses.append(f"h.{column} = ?")
            params.append(value)
    return clauses, params


def _held(owners: str, filters: Filters, source: str) -> tuple[str, list]:
    """"Some owner holds printing ``p``, in a copy that passes the filters." The
    + keeps the planner on the index by printing."""
    clauses, params = _copy_clauses(filters)
    if filters.min_free:
        clauses.append(_free(source))
    where = " AND ".join(["h.printing = p.printing_id", f"+h.owner {_IN}", *clauses])
    # One owner's own count, never all the friends added together.
    group = " GROUP BY h.owner HAVING COUNT(*) >= ?" if filters.min_free > 1 else ""
    sql = f"EXISTS (SELECT 1 FROM {source}collection h WHERE {where}{group})"
    return sql, [owners, *params, *([filters.min_free] if group else [])]


def held_test(owners: list[str]) -> str:
    """"Some owner holds printing ``p``", written out: for a sort term, which is
    repeated through a statement and can bind nothing."""
    listed = ", ".join(f"'{paths.validate_database_id(o)}'" for o in owners)
    return (f"EXISTS (SELECT 1 FROM {COPIES}collection h"
            f" WHERE h.printing = p.printing_id AND +h.owner IN ({listed}))")


def held_printings(conn, owners: list[str]) -> list[str] | None:
    """The printings `owners` hold, or None where their copies are too many to
    start a search from."""
    return _few_copies(conn, json.dumps(owners), Filters(), COPIES)


def held_clause(conn, owners: list[str]) -> tuple[str, list, bool]:
    """(sql, params, narrow): "some owner holds printing ``p``", for a search of
    another table than these cards. A narrow clause names the printings, so that
    the search can start from them; a broad one is tried against each printing
    the search walks."""
    if not owners:
        return "0", [], True
    printings = held_printings(conn, owners)
    if printings is None:
        sql, params = _held(json.dumps(owners), Filters(), COPIES)
        # The + keeps newer SQLite from turning the EXISTS into a join, which it
        # may then try after every other table of the search.
        return f"+{sql}", params, False
    return "p.printing_id IN (SELECT value FROM json_each(?))", [json.dumps(printings)], True


def _few_copies(conn, owners: str, filters: Filters, source: str) -> list[str] | None:
    """The printings of the matching copies, or None where the copies are many."""
    clauses, params = _copy_clauses(filters)
    if filters.min_free:
        clauses.append(_free(source))
    where = " AND ".join([f"h.owner {_IN}", *clauses])
    rows = conn.execute(
        f"SELECT h.printing FROM {source}collection h NOT INDEXED WHERE {where} LIMIT ?",
        [owners, *params, WALK_ABOVE + 1]).fetchall()
    return None if len(rows) > WALK_ABOVE else sorted({r[0] for r in rows})


def _apart(conn, statements: list[tuple]) -> list[list]:
    """The rows of each (sql, params), run at once, each on a connection of its
    own to the copy file `conn` has attached."""
    path = next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "friends")

    def run(statement):
        with contextlib.closing(sqlite3.connect(":memory:", uri=True)) as own:
            own.execute("ATTACH DATABASE ? AS friends", (f"file:{quote(path)}?mode=ro",))
            return own.execute(*statement).fetchall()

    with ThreadPoolExecutor(PARTS) as pool:
        return list(pool.map(run, statements))


def _several_free_queries(owners: str, filters: Filters) -> list[tuple[str, list]]:
    """One statement for each stretch of printing ids, finding the printings an
    owner has `min_free` free of. Loose copies are counted from the index by
    printing alone; decks and cubes are asked only of who has enough of those."""
    clauses, params = _copy_clauses(filters)
    loose = " AND ".join(["h.printing >= ?", "h.printing < ?", LOOSE_SQL, *clauses])
    free = " AND ".join(["h.printing = g.printing", "h.owner = g.owner", FREE_SQL, *clauses])
    sql = (f"SELECT g.printing FROM (SELECT h.printing, h.owner FROM friends.collection h"
           f" WHERE {loose} GROUP BY h.printing, h.owner"
           f" HAVING COUNT(*) >= ? AND h.owner {_IN}) g"
           f" WHERE (SELECT COUNT(*) FROM friends.collection h WHERE {free}) >= ? LIMIT ?")
    # Printing ids are UUIDs, so their first hex digit shares them out evenly.
    edges = ["", *(f"{16 * n // PARTS:x}" for n in range(1, PARTS)), "\U0010ffff"]
    return [(sql, [low, high, *params, filters.min_free, owners, *params, filters.min_free,
                   WALK_ABOVE + 1])
            for low, high in zip(edges, edges[1:])]


def _several_free(conn, owners: str, filters: Filters, source: str) -> list[str] | None:
    """The printings some owner has `min_free` free of, or None where they are many."""
    if source == MINE:
        # One owner, read off their own index by printing: nothing to share out.
        clauses, params = _copy_clauses(filters)
        where = " AND ".join([f"h.owner {_IN}", _free(source), *clauses])
        rows = conn.execute(
            f"SELECT h.printing FROM {source}collection h WHERE {where}"
            " GROUP BY h.printing HAVING COUNT(*) >= ? LIMIT ?",
            [owners, *params, filters.min_free, WALK_ABOVE + 1]).fetchall()
    else:
        parts = _apart(conn, _several_free_queries(owners, filters))
        rows = [r for part in parts for r in part]
    return None if len(rows) > WALK_ABOVE else sorted({r[0] for r in rows})


def _joins(where: str) -> str:
    joins = ""
    if "card." in where:
        joins += " CROSS JOIN cards card ON card.oracle_id = p.oracle_id"
    if "s." in where:
        joins += " CROSS JOIN sets s ON s.set_code = p.set_code"
    return joins


def _from_cards(search: Search, where: str) -> str:
    sets = " CROSS JOIN sets s ON s.set_code = p.set_code" if "s." in where else ""
    return f"cards card CROSS JOIN printings p ON p.oracle_id = card.oracle_id{sets}"


def _matches_fewer(conn, search: Search, where: str, limit: int) -> bool:
    """Whether the search alone matches fewer than `limit` printings."""
    source = _from_cards(search, where) if search.card_where else f"printings p{_joins(where)}"
    clause, params = where, list(search.params)
    if search.card_where:
        clause = f"{search.card_where} AND ({where})"
        params = [*search.card_params, *params]
    found = conn.execute(
        f"SELECT COUNT(*) FROM (SELECT 1 FROM {source} WHERE {clause} LIMIT ?)",
        [*params, limit]).fetchone()[0]
    return found < limit


def _few_cards(conn, search: Search, where: str) -> bool:
    """Whether the search alone matches few printings."""
    return search.where != "1=1" and _matches_fewer(conn, search, where, WALK_ABOVE + 1)


def fewer_than_matches(conn, owner: str, search: Search, price: str) -> list[str] | None:
    """The printings of one owner's copies, where those copies are too many for
    `held_clause` to name and still no more than the printings `search` matches:
    the search starts from them. `search` is all of it but who holds a card."""
    owners = json.dumps([owner])
    held = f"FROM friends.collection h NOT INDEXED WHERE h.owner {_IN}"
    copies = conn.execute(f"SELECT COUNT(*) {held}", [owners]).fetchone()[0]
    where = search.where.replace(PRICE_EXPR, f"p.{price}")
    if copies <= WALK_ABOVE or _matches_fewer(conn, search, where, copies):
        return None
    return sorted({r[0] for r in conn.execute(f"SELECT h.printing {held}", [owners])})


def page_query(conn, owners: list[str], search: Search, filters: Filters, *, sort: str,
               descending: bool, price: str, limit: int, offset: int,
               source: str = COPIES) -> tuple[str, list]:
    """The statement that finds one page's printing ids, in order. `price` is the
    printing's column the viewer is shown: price_tcg or price_ck."""
    owner_list = json.dumps(owners)
    where = search.where.replace(PRICE_EXPR, f"p.{price}")
    held, held_params = _held(owner_list, filters, source)
    order = [f"p.{price}", "p.card_name", "p.printing_id"] if sort == "price" else [
        "p.card_name", "p.printing_id"]
    params: list = []

    several = filters.min_free > 1
    # Counting copies of several reads them all, which few matching cards spare.
    cards = several and _few_cards(conn, search, where)
    copies = None if cards else (_several_free if several else _few_copies)(
        conn, owner_list, filters, source)
    if copies is not None:
        start = (f"json_each(?) own CROSS JOIN printings p ON p.printing_id = own.value"
                  f"{_joins(where)}")
        params.append(json.dumps(copies))
        narrow = True
    elif cards or (not several and _few_cards(conn, search, where)):
        narrow = True
        if search.card_where:
            start = _from_cards(search, where)
            where = f"{search.card_where} AND ({where})"
            params += search.card_params
        else:
            start = f"printings p{_joins(where)}"
    else:
        narrow = False
        start = f"printings p{_joins(where)}"
        # Matches too many to find by their own index: the order's index is walked.
        where = where.replace("p.printing_id IN", "+p.printing_id IN")
        if sort != "price":
            where = where.replace(f"p.{price}", f"+p.{price}")

    if narrow:
        order[0] = f"+{order[0]}"
    way = "DESC" if descending else "ASC"
    sql = (f"SELECT p.printing_id FROM {start} WHERE ({where}) AND {held}"
           f" ORDER BY {', '.join(f'{term} {way}' for term in order)} LIMIT ? OFFSET ?")
    return sql, [*params, *search.params, *held_params, limit, offset]


def printings(conn, ids: list[str], price: str) -> list[dict]:
    """The card facts of these printings, in this order."""
    rows = conn.execute(
        f"""
        SELECT p.printing_id, card.oracle_id, card.name, card.type_line, card.mana_cost,
               card.cmc, p.set_code, s.set_name, p.collector_number, p.rarity, p.layout,
               p.image_uri, p.artist, p.finishes, p.frame_effects, p.border_color,
               p.full_art, p.promo, p.{price} AS price
        FROM json_each(?) page
        CROSS JOIN printings p ON p.printing_id = page.value
        JOIN cards card ON card.oracle_id = p.oracle_id
        JOIN sets s ON s.set_code = p.set_code
        ORDER BY page.key
        """,
        (json.dumps(ids),),
    )
    return [dict(row) for row in rows]


def lines(conn, ids: list[str], owners: list[str], filters: Filters,
          source: str = COPIES) -> dict[str, list[dict]]:
    """{printing_id: the lines under it that pass the filters}: one for each
    owner, finish, condition and language, with how many the owner has and how
    many are free."""
    clauses, params = _copy_clauses(filters)
    where = " AND ".join([f"h.printing {_IN}", f"+h.owner {_IN}", *clauses])
    rows = conn.execute(
        f"""
        SELECT h.printing, h.owner, h.finish, h.condition, h.language,
               COUNT(*) AS count, SUM({_free(source)}) AS free, SUM(h.listed) AS listed
        FROM {source}collection h
        WHERE {where}
        GROUP BY h.printing, h.owner, h.finish, h.condition, h.language
        """,
        [json.dumps(ids), json.dumps(owners), *params],
    ).fetchall()
    free: dict[tuple, int] = {}
    for row in rows:
        key = row["printing"], row["owner"]
        free[key] = free.get(key, 0) + row["free"]
    out: dict[str, list[dict]] = {i: [] for i in ids}
    for row in rows:
        if filters.min_free and not (
                row["free"] and free[row["printing"], row["owner"]] >= filters.min_free):
            continue
        out[row["printing"]].append(
            {k: row[k] for k in row.keys() if k != "printing"})
    return out


def holders_query(oracle_ids: list[str], owners: list[str]) -> tuple[str, list]:
    """How many of each card these owners have and how many are free, every
    printing, finish and condition added together. It starts from the cards."""
    sql = f"""
        SELECT p.oracle_id, h.owner, COUNT(*) AS count, SUM({FREE_SQL}) AS free
        FROM json_each(?) asked
        CROSS JOIN printings p ON p.oracle_id = asked.value
        CROSS JOIN friends.collection h ON h.printing = p.printing_id
        WHERE +h.owner {_IN}
        GROUP BY p.oracle_id, h.owner
    """
    return sql, [json.dumps(oracle_ids), json.dumps(owners)]


def options(conn, owners: list[str], source: str = COPIES) -> dict:
    """What the filters can be set to: the finishes and languages these owners
    have, and every condition."""
    if source == MINE:
        found = [conn.execute(_MENU_SQL.replace(COPIES, source), [json.dumps(owners)]).fetchall()]
    else:
        shares = [owners[n::PARTS] for n in range(PARTS)]
        found = _apart(conn, [(_MENU_SQL, [json.dumps(share)]) for share in shares if share])
    rows = [row for part in found for row in part]
    return {"finishes": sorted({finish for finish, _ in rows}),
            "languages": sorted({language for _, language in rows}),
            "conditions": list(CONDITIONS)}
