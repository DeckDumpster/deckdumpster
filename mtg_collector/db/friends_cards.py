"""Reading a person's file of friends' cards (db/friends_copy.py): one line a
printing, with its owners' lines under it.

The connection is the viewer's own, which reads the card catalogue; their copy
file is attached to it as ``friends``, read-only, the materializer being its only
writer. Who may be seen is not decided here: every query takes the owners, from
``services/friends.py``.

A page is found in one of two ways. A broad search walks the index of its order
and stops at the last row, with every part of the order in one direction; a
narrow one starts from the matching cards, or from the matching copies, and
sorts them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from urllib.parse import quote

from mtg_collector.db import friends_copy
from mtg_collector.search import PRICE_EXPR, SearchError, compile_query, parse_query
from mtg_collector.search.ast_nodes import AndNode, ComparisonNode, NotNode, OrNode
from mtg_collector.search.compiler import CompiledQuery, reads_a_copy
from mtg_collector.utils import CONDITIONS

#: A search or a filter matching more than this many is broad.
WALK_ABOVE = 5_000
PAGE_SIZE = 100
SORTS = ("name", "price")

#: FREE_COPY_SQL (db/models.py) over one owner's copy ``h`` in a copy file, where
#: only owned and listed cards travel and a binder or box is one flag.
FREE_SQL = (
    "h.listed = 0 AND h.stowed = 0"
    " AND NOT EXISTS (SELECT 1 FROM friends.deck_cards x"
    " WHERE x.owner = h.owner AND x.copy_id = h.id)"
    " AND NOT EXISTS (SELECT 1 FROM friends.cube_copies x"
    " WHERE x.owner = h.owner AND x.collection_id = h.id)"
)

_IN = "IN (SELECT value FROM json_each(?))"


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


def _held(owners: str, filters: Filters) -> tuple[str, list]:
    """"Some owner holds printing ``p``, in a copy that passes the filters." The
    + keeps the planner on the index by printing."""
    clauses, params = _copy_clauses(filters)
    if filters.min_free:
        clauses.append(FREE_SQL)
    where = " AND ".join(["h.printing = p.printing_id", f"+h.owner {_IN}", *clauses])
    # One owner's own count, never all the friends added together.
    group = " GROUP BY h.owner HAVING COUNT(*) >= ?" if filters.min_free > 1 else ""
    sql = f"EXISTS (SELECT 1 FROM friends.collection h WHERE {where}{group})"
    return sql, [owners, *params, *([filters.min_free] if group else [])]


def held_printings(conn, owners: list[str]) -> list[str] | None:
    """The printings `owners` hold, or None where their copies are too many to
    start a search from."""
    return _few_copies(conn, json.dumps(owners), Filters())


def held_clause(conn, owners: list[str]) -> tuple[str, list, bool]:
    """(sql, params, narrow): "some owner holds printing ``p``", for a search of
    another table than these cards. A narrow clause names the printings, so that
    the search can start from them; a broad one is tried against each printing
    the search walks."""
    if not owners:
        return "0", [], True
    printings = held_printings(conn, owners)
    if printings is None:
        sql, params = _held(json.dumps(owners), Filters())
        return sql, params, False
    return "p.printing_id IN (SELECT value FROM json_each(?))", [json.dumps(printings)], True


def _few_copies(conn, owners: str, filters: Filters) -> list[str] | None:
    """The printings of the matching copies, or None where the copies are many."""
    clauses, params = _copy_clauses(filters)
    if filters.min_free:
        clauses.append(FREE_SQL)
    where = " AND ".join([f"h.owner {_IN}", *clauses])
    rows = conn.execute(
        f"SELECT h.printing FROM friends.collection h NOT INDEXED WHERE {where} LIMIT ?",
        [owners, *params, WALK_ABOVE + 1]).fetchall()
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


def _few_cards(conn, search: Search, where: str) -> bool:
    """Whether the search alone matches few printings."""
    if search.where == "1=1":
        return False
    source = _from_cards(search, where) if search.card_where else f"printings p{_joins(where)}"
    clause, params = where, list(search.params)
    if search.card_where:
        clause = f"{search.card_where} AND ({where})"
        params = [*search.card_params, *params]
    found = conn.execute(
        f"SELECT COUNT(*) FROM (SELECT 1 FROM {source} WHERE {clause} LIMIT ?)",
        [*params, WALK_ABOVE + 1]).fetchone()[0]
    return found <= WALK_ABOVE


def page_query(conn, owners: list[str], search: Search, filters: Filters, *, sort: str,
               descending: bool, price: str, limit: int, offset: int) -> tuple[str, list]:
    """The statement that finds one page's printing ids, in order. `price` is the
    printing's column the viewer is shown: price_tcg or price_ck."""
    owner_list = json.dumps(owners)
    where = search.where.replace(PRICE_EXPR, f"p.{price}")
    held, held_params = _held(owner_list, filters)
    order = [f"p.{price}", "p.card_name", "p.printing_id"] if sort == "price" else [
        "p.card_name", "p.printing_id"]
    params: list = []

    copies = _few_copies(conn, owner_list, filters)
    if copies is not None:
        source = (f"json_each(?) own CROSS JOIN printings p ON p.printing_id = own.value"
                  f"{_joins(where)}")
        params.append(json.dumps(copies))
        narrow = True
    elif _few_cards(conn, search, where):
        narrow = True
        if search.card_where:
            source = _from_cards(search, where)
            where = f"{search.card_where} AND ({where})"
            params += search.card_params
        else:
            source = f"printings p{_joins(where)}"
    else:
        narrow = False
        source = f"printings p{_joins(where)}"
        # Matches too many to find by their own index: the order's index is walked.
        where = where.replace("p.printing_id IN", "+p.printing_id IN")
        if sort != "price":
            where = where.replace(f"p.{price}", f"+p.{price}")

    if narrow:
        order[0] = f"+{order[0]}"
    way = "DESC" if descending else "ASC"
    sql = (f"SELECT p.printing_id FROM {source} WHERE ({where}) AND {held}"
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


def lines(conn, ids: list[str], owners: list[str], filters: Filters) -> dict[str, list[dict]]:
    """{printing_id: the lines under it that pass the filters}: one for each
    owner, finish, condition and language, with how many the owner has and how
    many are free."""
    clauses, params = _copy_clauses(filters)
    where = " AND ".join([f"h.printing {_IN}", f"+h.owner {_IN}", *clauses])
    rows = conn.execute(
        f"""
        SELECT h.printing, h.owner, h.finish, h.condition, h.language,
               COUNT(*) AS count, SUM({FREE_SQL}) AS free, SUM(h.listed) AS listed
        FROM friends.collection h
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


def options(conn, owners: list[str]) -> dict:
    """What the filters can be set to: the finishes and languages these owners
    have, and every condition."""
    held = {column: [r[0] for r in conn.execute(
        f"SELECT DISTINCT {column} FROM friends.collection NOT INDEXED "
        f"WHERE owner {_IN} ORDER BY 1", (json.dumps(owners),))] for column in
        ("finish", "language")}
    return {"finishes": held["finish"], "languages": held["language"],
            "conditions": list(CONDITIONS)}
