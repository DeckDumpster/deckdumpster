"""The collection family: native FastAPI handlers.

Every ``/api/collection*`` route and the ``/api/search`` alias. The logic lives
in plain functions of ``(get_conn, ...)`` returning a ``Json``; the native
routes below call them. Query parameters are read with ``parse_qs``, so a bad
one is a 400 with an error body, never FastAPI's 422.
"""

from __future__ import annotations

import contextlib
import functools
import json
import re

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from mtg_collector.db import page_cursor
from mtg_collector.db.enrich import (
    CK_PRICE_SQL,
    ROW_IS_FOIL,
    TCG_PRICE_SQL,
    enrich_columns,
    enrich_joins,
    enrich_price_joins,
    first_price_source,
    price_sql,
    printing_price_column,
    row_price_lookup_sql,
)
from mtg_collector.native_reply import (
    Json,
    params,
    request_tenant_id,
    respond,
    tenant_opener,
)
from mtg_collector.services import friends, friends_cards
from mtg_collector.services.page_params import (
    PageParamError,
    _parse_known_total,
    _parse_page_params,
)
from mtg_collector.services.value import collection_summary

#: A result of more rows than this is read in the sort's own order, off that
#: order's index, and stops at the page. A smaller one is found by whatever
#: index the search can use and then sorted: walking the catalogue for a page of
#: a few hundred matches would read most of it.
WALK_ABOVE = 5_000

#: A term naming none of these is the same for every row with no copy.
_OF_A_COPY = re.compile(r"(?<![\w.])(?:c|dc|d|b|bx|o|cu|hc)\.")

#: Stand-in for "the card name", substituted per template in collection_list.
#: The name is denormalised onto both `printings` and `collection` so that
#: whichever table a template drives from carries its own sort key; which of
#: the two copies a query reads is a property of the template, not of the sort.
_NAME = "<card_name>"


# /api/collection prices and Card Kingdom link, folded into the main query.
# The joins themselves live in mtg_collector/db/enrich.py, because the deck
# page and the binder-page view render the same three values and used to each
# carry their own copy of the logic; see that module for why every join binds
# zero parameters and matches at most one row.
# This endpoint lists *copies*, so it prices each one in the finish it was
# recorded in, and a row with no copy (is:unowned) as its printing is. The Card Kingdom link resolves to the front face's uuid
# (mtgjson_faces, via enrich.py) so this page, /card/:set/:cn, the binder grid
# and the deck page cannot drift into linking one card to two products.
_ENRICH_JOINS = enrich_joins(ROW_IS_FOIL)

# The price joins alone -- every _ENRICH_JOINS entry that a display price can be
# built from, without the ck_url lookup.  The totals scan the whole result, so
# they take this rather than the full set.
_ENRICH_PRICE_JOINS = enrich_price_joins(ROW_IS_FOIL)

_ENRICH_COLUMNS = enrich_columns(ROW_IS_FOIL)


# The one price the client renders, and the joins that expression is built from.
# The `price_sources` setting picks it: the first entry is the column the table
# shows, so it is also what `sort=price` orders by, what the status-line totals
# are summed from, and what the `price:` search keyword filters on.  One number
# on screen, one number every control acts on.
_CK_PRICE_SQL = CK_PRICE_SQL
_TCG_PRICE_SQL = TCG_PRICE_SQL
_CK_PRICE_JOINS = _ENRICH_JOINS[:2]
_TCG_PRICE_JOINS = _ENRICH_JOINS[2:3]


def _display_price(conn) -> tuple[str, str, list[str]]:
    """(first source, the price expression, the joins that expression needs)."""
    first_source = first_price_source(conn)
    joins = _CK_PRICE_JOINS if first_source == "ck" else _TCG_PRICE_JOINS
    return first_source, price_sql(first_source), list(joins)


#: The count body's whole SELECT list.  It reads no column, which is why the
#: count can drop more joins than the totals can.
_COUNT_SELECT = "1"


def _keep_join(alias: str, join_sql: str) -> str:
    """Every join, unconditionally -- what the page and the totals bodies take."""
    return join_sql


# `total`, `total_qty` and `total_value` are produced by aggregating over a
# body whose SELECT list reads almost nothing -- the literal 1 for the count,
# a qty expression and a price for the totals.  Every join that list does not
# reach, and that the WHERE and the conditional joins do not reach either, is
# one the body walks 110,018 times for columns nothing reads.  Measured
# in-process on a 110,018-printing catalogue with 15,045 owned copies and
# 440,072 price rows, no ANALYZE, changing only this code: `is:unowned`'s first
# paint 1,602 ms -> 183 ms, the owned page's 472 ms -> 319 ms (de-5l08).
#
# Most of that is one plan change rather than the seeks themselves.  The count
# body scans idx_printings_card_name, and reading `p.oracle_id` for the `cards`
# join is what stops that scan being a *covering* one -- the count alone
# measured 1,004 ms with cards/sets/orders and 65 ms without.
#
# Three separate arguments say a dropped join cannot change the answer, and
# each join is dropped on the strength of exactly one of them:
#
#   `orders`, `decks`, `binders` -- joined on an INTEGER PRIMARY KEY, so each
#   matches at most one row, and each is a LEFT JOIN, so each matches at least
#   one.  Row count is unchanged whatever the data holds.
#
#   `cards`, `sets` -- joined on the other table's PRIMARY KEY, so at most one
#   row again; INNER, so dropping them can only change the answer if a printing
#   exists whose oracle_id or set_code has no parent row.  It cannot:
#   `PrintingRepository.upsert` is the only INSERT INTO printings in this
#   codebase, both columns are NOT NULL REFERENCES, and every path that writes
#   printings opens its connection through
#   `get_connection(get_shared_write_path(...))` -- which is the branch that
#   sets `PRAGMA foreign_keys = ON`, in split-DB mode and monolithic mode
#   alike, so SQLite rejects the orphan at INSERT.  The 110,018-printing
#   production catalogue holds zero of them in either direction.
#
#   `deck_cards` -- the one join here that can fan a row out, so it is dropped
#   only on a template that GROUPs, where the key names no dc column and the
#   duplicates collapse back into the same groups.  `expand=copies` has no
#   GROUP BY and pages those duplicates, so it passes `groups=False` and keeps
#   the join.
#
# None of this applies to the page body, whose SELECT list renders columns from
# all of them.
def _aggregate_body_joins(*fragments: str, groups: bool):
    """Return `keep(alias, join_sql)` for one aggregate body: the SQL, or "".

    `fragments` is every piece of SQL that body will carry apart from the joins
    themselves -- its SELECT list, its WHERE, and its conditional-join block.
    An alias can be needed by any of the three: `is:wanted`'s wishlist join
    reads `card.oracle_id`, and the totals' SELECT list reads whichever price
    the `price_sources` setting picked.  Passing the real strings rather than
    trusting a comment is what makes a later edit to any of them keep its join.
    """
    def reads(alias: str) -> bool:
        # Anchored on the left so the `s.` in `printings.set_code` is not read
        # as a reference to the `sets` alias.
        pattern = re.compile(rf"(?<![\w.]){re.escape(alias)}\.")
        return any(pattern.search(f) for f in fragments)

    def keep(alias: str, join_sql: str) -> str:
        if alias == "dc" and (not groups or reads("d")):
            # `decks` is joined through `deck_cards`, so the two go together.
            return join_sql
        return join_sql if reads(alias) else ""

    return keep

# A grouped row counts several copies, so a placement is the row's only when
# every copy it counts has it. Rows are not split per deck: a deck column in
# the grouping key would force the sort idx_collection_card_name avoids.
# COUNT(DISTINCT ...) because the deck join can repeat a copy.
_SAME_DECK_AND_ZONE = (
    "CASE WHEN COUNT(DISTINCT dc.collection_id) = COUNT(DISTINCT c.id)"
    " AND MIN(dc.deck_id) = MAX(dc.deck_id) AND MIN(dc.zone) = MAX(dc.zone)"
)
_SAME_BINDER = (
    "CASE WHEN COUNT(DISTINCT CASE WHEN c.binder_id IS NOT NULL THEN c.id END)"
    " = COUNT(DISTINCT c.id) AND MIN(c.binder_id) = MAX(c.binder_id)"
)
_SAME_BOX = _SAME_BINDER.replace("binder_id", "box_id")
# Not part of a row's identity: a row names an order only when all its copies share it.
_SAME_ORDER = _SAME_BINDER.replace("binder_id", "order_id")
_SAME_CUBE = (
    "CASE WHEN COUNT(DISTINCT hc.collection_id) = COUNT(DISTINCT c.id)"
    " AND MIN(hc.cube_id) = MAX(hc.cube_id)"
)
# One alias to keep or drop for both: a copy has at most one cube_copies row, so
# neither join can change a count.
_CUBE_JOINS = (
    "LEFT JOIN cube_copies hc ON hc.collection_id = c.id"
    " LEFT JOIN cubes cu ON cu.id = hc.cube_id"
)


def _holder(deck: str, cube: str, binder: str, box: str, order: str, nobody: str) -> str:
    """One value per copy, chosen by what holds it; NULL on a row with no copy.

    An order holds a copy only while it is in the mail: a copy that has arrived
    keeps its order_id, and is where its deck, cube, binder or box says, or nowhere.
    """
    return (
        "CASE WHEN c.id IS NULL THEN NULL"
        f" WHEN dc.deck_id IS NOT NULL THEN {deck}"
        f" WHEN hc.cube_id IS NOT NULL THEN {cube}"
        f" WHEN c.binder_id IS NOT NULL THEN {binder}"
        f" WHEN c.box_id IS NOT NULL THEN {box}"
        f" WHEN c.status = 'ordered' AND o.id IS NOT NULL THEN {order}"
        f" ELSE {nobody} END"
    )


_HOLDER_KEY = _holder(
    "'deck:' || dc.deck_id", "'cube:' || hc.cube_id", "'binder:' || c.binder_id",
    "'box:' || c.box_id", "'order:' || o.id", "'unassigned:'",
)
_HOLDER_NAME = _holder(
    "d.name", "cu.name", "b.name", "bx.name",
    "COALESCE(o.seller_name, 'Order') || ' #' || COALESCE(o.order_number, o.id)",
    "'Unassigned'",
)
# A grouped row's holder and status are its copies' only when they all agree.
# The keys are compared, not the names: two binders may share a name.
_SPLIT = f"MIN({_HOLDER_KEY}) <> MAX({_HOLDER_KEY})"
_GROUP_HOLDER_KEY = f"CASE WHEN {_SPLIT} THEN 'mixed:' ELSE MIN({_HOLDER_KEY}) END"
_GROUP_HOLDER_NAME = f"CASE WHEN {_SPLIT} THEN 'mixed' ELSE MIN({_HOLDER_NAME}) END"
_GROUP_ORDER_COLUMNS = ", ".join(
    f"{_SAME_ORDER} THEN MIN({column}) END as {name}" for column, name in (
        ("c.order_id", "order_id"), ("o.seller_name", "order_seller"),
        ("o.order_number", "order_number"), ("o.order_date", "order_date"),
        ("c.purchase_price", "purchase_price"),
    )
)
_GROUP_STATUS = "CASE WHEN MIN(c.status) <> MAX(c.status) THEN 'mixed' ELSE MIN(c.status) END"
# Where a copy is held, under the names a row carries, when its copies agree.
_GROUP_PLACE_COLUMNS = f"""
                {_SAME_DECK_AND_ZONE} THEN MIN(dc.deck_id) END as deck_id,
                {_SAME_DECK_AND_ZONE} THEN MIN(dc.zone) END as deck_zone,
                {_SAME_BINDER} THEN MIN(c.binder_id) END as binder_id,
                {_SAME_DECK_AND_ZONE} THEN MIN(d.name) END as deck_name,
                {_SAME_BINDER} THEN MIN(b.name) END as binder_name,
                {_SAME_BOX} THEN MIN(c.box_id) END as box_id,
                {_SAME_BOX} THEN MIN(bx.name) END as box_name,
                {_SAME_CUBE} THEN MIN(hc.cube_id) END as cube_id,
                {_SAME_CUBE} THEN MIN(cu.name) END as cube_name,
"""
#: A copy the person has. The + keeps the planner off idx_collection_status,
#: which would read every such copy once per printing.
_HELD = "+c.status IN ('owned', 'ordered')"
# Sort keys each template resolves to its own expression, as it does _NAME.
_LOCATION = "<location>"
_STATUS = "<status>"


def _location(key: str | None, name: str | None) -> dict | None:
    if key is None:
        return None
    kind, _, holder_id = key.partition(":")
    return {"kind": kind, "id": int(holder_id) if holder_id else None, "name": name}


def _add_places(conn, cards: list[dict], places_sql: str, sql_params: list, identity: tuple):
    """Give every mixed card's location the holders of its copies and their counts.

    `places_sql` counts, per row identity and holder, the copies of the
    printings it is handed that pass the page's own filter. One statement for
    the whole page, and one bound parameter whatever the page holds.
    """
    mixed = {tuple(c.get(k) for k in identity): c["location"] for c in cards
             if c["location"] and c["location"]["kind"] == "mixed"}
    if not mixed:
        return
    for location in mixed.values():
        location["places"] = []
    printing_ids = json.dumps(sorted({c["printing_id"] for c in cards
                                      if tuple(c.get(k) for k in identity) in mixed}))
    for row in conn.execute(places_sql, [*sql_params, printing_ids]):
        location = mixed.get(tuple(row[k] for k in identity))
        # The printing's other rows are counted too, and are not all mixed.
        if location is not None:
            location["places"].append(
                {**_location(row["holder_key"], row["holder_name"]), "count": row["qty"]})
    for location in mixed.values():
        location["places"].sort(
            key=lambda p: (-p["count"], p["name"].casefold(), p["kind"], p["id"] or 0))


def collection_list(get_conn, params: dict, me: str | None = None):
    """Return aggregated collection data with Scryfall-style search.

    The `q` param accepts full Scryfall query syntax plus collection
    extensions (status:, added:, price:, deck:, binder:, is:wanted, etc.).
    When no status: is in the query, defaults to status:owned.

    `include_unowned=setting` (the Collection page) applies the person's
    "include cards I don't own" setting: a search about cards also returns one
    row for each matching printing they have no owned or ordered copy of, and
    `owned_first=1` puts the owned rows ahead of the others, and of those the
    ones a friend holds ahead of the ones nobody does.

    `me` is the account database_id, for friends' cards (include:friends,
    friend:). Either word searches the person's own cards and their friends'
    alone, whatever the setting; a row a friend holds says so in `friends`.
    """
    from mtg_collector.search import (
        PRICE_EXPR,
        SearchError,
        compile_query,
        parse_query,
    )

    try:
        limit, offset = _parse_page_params(params)
        known_total = _parse_known_total(params)
    except PageParamError as e:
        return Json({"error": str(e)}, 400)

    cursor_token = params.get("cursor", [""])[0].strip()
    if cursor_token and params.get("offset", [""])[0].strip():
        return Json({"error": "cursor and offset are exclusive; send one"}, 400)

    q = params.get("q", [""])[0]
    sort = params.get("sort", [""])[0]
    order = params.get("order", [""])[0]
    expand_copies = params.get("expand", [""])[0] == "copies"

    # Explicit card list: ?cards=set:cn,set:cn,... (shared links)
    cards_param = params.get("cards", [""])[0]
    card_pairs = []
    if cards_param:
        for entry in cards_param.split(","):
            entry = entry.strip()
            if ":" in entry:
                sc, cn = entry.split(":", 1)
                card_pairs.append((sc.lower(), cn))

    conn = get_conn()
    shown = friends_cards.CollectionSearch(conn, me)
    # Whether a friend: clause names its printings, so that they can drive.
    narrow_friends = []

    def friend_clause(name: str) -> tuple[str, list]:
        sql, friend_params, narrow = shown.clause(name)
        narrow_friends.append(narrow)
        return sql, friend_params

    # Parse and compile the Scryfall query
    tz = params.get("tz", [""])[0] or None
    where_sql = "1=1"
    sql_params: list = []
    compiled = None
    friend_search = False
    if q:
        try:
            ast = parse_query(q)
            compiled = compile_query(ast, tz=tz, friends=friend_clause)
            where_sql = compiled.where_sql
            sql_params = list(compiled.params)
            friend_search = bool(compiled.include_friends or compiled.friend_names)
            # Refused while sharing is off, whichever word asks.
            if friend_search:
                shown.people()
        except SearchError as e:
            conn.close()
            return Json({"error": str(e), "position": e.position}, 400)
        except friends.FriendsRefused as e:
            conn.close()
            return Json({"error": str(e)}, 400)

    # is:unowned flips to the LEFT-JOIN template so cards not in the
    # collection can appear in results.
    include_unowned = bool(compiled and compiled.include_unowned)

    # A shared link's card list is what it is, whatever the reader's setting.
    preferred = False
    if params.get("include_unowned", [""])[0] == "setting" and not card_pairs:
        setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'include_unowned'"
        ).fetchone()
        preferred = setting is not None and setting["value"] == "1"

    # Status default: owned (unless query has explicit status: filter)
    has_status = compiled and compiled.has_status_filter
    # Owned copies as ever, and one row for each other matching printing. A
    # search that names a status, or is about copies, keeps to the copies.
    mixed = bool(
        (preferred or friend_search) and compiled and compiled.about_cards and not has_status)
    if not has_status and not card_pairs and not include_unowned and not mixed:
        if where_sql == "1=1":
            where_sql = "c.status IN ('owned', 'ordered')"
        else:
            where_sql = f"c.status IN ('owned', 'ordered') AND ({where_sql})"

    # A friend search that can list cards the person has no copy of keeps to
    # theirs and their friends'; a friend: every match must pass does that itself.
    from_friend = False
    if friend_search:
        narrow = any(narrow_friends)
        # A search limited to one friend, whose copies are too many to have been
        # named, still starts from them where the other words match more cards.
        if not narrow and (mixed or include_unowned):
            for name in compiled.required_friends:
                held = shown.start_from(name, compiled)
                if held is not None:
                    from_friend = narrow = True
                    # A bare word's printings are tested, not looked up first.
                    where_sql = where_sql.replace("p.printing_id IN (SELECT", "+p.printing_id IN (SELECT")
                    sql_params = [json.dumps(held), *sql_params]
                    where_sql = f"p.printing_id IN (SELECT value FROM json_each(?)) AND ({where_sql})"
                    break
        if (mixed or include_unowned) and not compiled.required_friends:
            universe_sql, universe_params, universe_narrow = shown.own_and_friends()
            narrow = narrow or universe_narrow
            sql_params = universe_params + sql_params
            where_sql = universe_sql if where_sql == "1=1" else f"{universe_sql} AND ({where_sql})"
        compiled.narrows = compiled.narrows or narrow

    # Explicit card list filter (shared links)
    if card_pairs:
        pair_clauses = []
        pair_params = []
        for sc, cn in card_pairs:
            pair_clauses.append("(p.set_code = ? AND p.collector_number = ?)")
            pair_params.extend([sc, cn])
        card_filter = f"({' OR '.join(pair_clauses)})"
        # The card filter goes ahead of the query's clause, so do its values.
        sql_params = pair_params + sql_params
        where_sql = f"{card_filter} AND ({where_sql})" if where_sql != "1=1" else card_filter

    # The price column the client renders follows the price_sources
    # setting, so sorting, the totals below and the `price:` filter follow
    # it too — otherwise the table would order itself by, and filter itself
    # on, a number it is not showing.
    first_source, display_price_sql, _ = _display_price(conn)

    # `price:` compiles to a single alias for latest_prices, which the
    # compiler cannot resolve to one row per card on its own: the key is
    # (set_code, collector_number, source, price_type), and it has no
    # `settings` to say which source. Pinning price_type alone matched a
    # card priced by both TCG and Card Kingdom twice, and expand=copies has
    # no GROUP BY to collapse it — 600 owned copies were reported and
    # painted as 1200 (de-fb1). Substituting the displayed price drops the
    # alias entirely: a row with no copy reads its printing's own price, and a
    # copy's is read by subqueries over the same key as the joins the column is
    # shown from. A join here instead could be run ahead of the printings
    # (`price_lookup_sql`).
    if compiled and compiled.needs_price_join:
        where_sql = where_sql.replace(PRICE_EXPR, row_price_lookup_sql(first_source))
    requires_unowned = bool(compiled and compiled.requires_unowned)
    price_column = f"p.{printing_price_column(first_source)}"

    # Sort: use search engine order:/direction: if present, else URL params.
    # No sort_map value is unique, and neither is the card.name tiebreak
    # (~3.2 printings share a name), so every template below closes its
    # ORDER BY with the columns that identify one output row — the GROUP BY
    # key where there is one, c.id/dc.id for the per-copy template. Without
    # that the order is not total and paged responses drop and duplicate rows.
    # _NAME is resolved per template to the copy of the name that lives on
    # that template's *driving* table — p.card_name where printings drives,
    # c.card_name where collection does. Never card.name: reading the name
    # across the join cannot be made fast, because the GROUP BY pins the
    # driving table and cards can therefore never be the outer loop, so
    # idx_cards_name is unreachable for ordering with or without a tiebreak.
    # Both copies are denormalised from cards.name and carry the same value.
    sort_map = {
        "name": _NAME,
        "cmc": "card.cmc",
        "type": "card.type_line",
        "condition": "c.condition",
        "rarity": "CASE p.rarity WHEN 'common' THEN 0 WHEN 'uncommon' THEN 1 WHEN 'rare' THEN 2 WHEN 'mythic' THEN 3 ELSE 4 END",
        "set": "p.set_code",
        "color": "card.color_identity",
        "qty": "qty",
        "collector_number": "CAST(p.collector_number AS INTEGER)",
        "date_added": "c.acquired_at",
        "added": "c.acquired_at",
        "location": _LOCATION,
        "status": _STATUS,
        # These three are expressions from _ENRICH_COLUMNS, whose joins are
        # unconditional and single-row, so they need no needs_*_join flag.
        #
        # `price` deliberately does NOT use _lp. That join pins price_type
        # but not source, and latest_prices' key is (set_code,
        # collector_number, source, price_type) — so with both a TCG and a
        # Card Kingdom price it matches twice. The GROUP BY templates hide
        # that by collapsing the duplicate (while making which source you
        # sorted by a coin toss), but expand=copies has no GROUP BY, and
        # paging a result with duplicated rows drops and repeats cards.
        # Nothing sent `sort` before the client began paging, so this was
        # unreachable rather than fixed.
        "price": display_price_sql,
        "tcg_price": _TCG_PRICE_SQL,
        "ck_price": _CK_PRICE_SQL,
    }
    if requires_unowned:
        # No row has a copy, so each price is the one on its printing.
        sort_map.update(price=price_column, tcg_price="p.price_tcg", ck_price="p.price_ck")
    if compiled and compiled.order_by:
        sort_col = sort_map.get(compiled.order_by, _NAME)
    else:
        sort_col = sort_map.get(sort, _NAME)
    if compiled and compiled.order_dir == "desc":
        order_dir = "DESC"
    elif order:
        order_dir = "DESC" if order == "desc" else "ASC"
    else:
        order_dir = "ASC"

    grouping = bool(
        (preferred or friend_search) and (mixed or include_unowned)
        and params.get("owned_first", [""])[0] == "1"
    )
    # The friends whose holdings make the group between the person's and nobody's:
    # the ones a row's mark counts.
    friend_group = shown.marked_owners(compiled.shown_friends) if grouping else []
    # Where no row is the person's, only a friend's holding can part them.
    owned_first = grouping and (not requires_unowned or bool(friend_group))

    sorting_by_name = sort_col == _NAME
    # The ORDER BY terms of the template that ran, in order, without their
    # direction: the sort key a cursor records and the next window seeks past.
    order_exprs: list[str] = []

    def _order_by(name_col: str, *identity_cols: str, location: str, status: str) -> str:
        """ORDER BY for a template, given its name column and row identity.

        The identity columns follow order_dir rather than being pinned ASC.
        An index can only be read backwards when every term inverts
        together, so `card_name DESC, printing_id ASC` falls back to a
        full sort — measured 4.3 s against 10 ms for `... DESC, ... DESC`.
        The direction of a tiebreak is arbitrary either way; it is there to
        make the order total, and it is equally total in either direction.

        The name is added as a secondary sort only when it is not already
        the primary. Repeating it would break the index prefix for nothing.
        """
        primary = (sort_col.replace(_NAME, name_col)
                   .replace(_LOCATION, f"({location}) COLLATE NOCASE")
                   .replace(_STATUS, status))
        terms = [f"{primary} {order_dir}"]
        if not sorting_by_name:
            terms.append(f"{name_col} {order_dir}")
        terms.extend(f"{col} {order_dir}" for col in identity_cols)
        if owned_first:
            # Every term runs in one direction, so the group term turns with it
            # to keep the owned rows ahead.
            mine = f"SUM(COALESCE({_HELD}, 0))"
            if friend_group:
                first, last = (2, 0) if order_dir == "DESC" else (0, 2)
                of_mine = "" if requires_unowned else f" WHEN {mine} > 0 THEN {first}"
                group = (f"(CASE{of_mine} WHEN {shown.held_test(friend_group)} THEN 1"
                         f" ELSE {last} END)")
            else:
                group = f"({mine} {'>' if order_dir == 'DESC' else '='} 0)"
            terms.insert(0, f"{group} {order_dir}")
        order_exprs[:] = [t.rsplit(" ", 1)[0] for t in terms]
        return "ORDER BY " + ", ".join(terms)

    def _group_by(name_col: str, *key_cols: str) -> str:
        """GROUP BY for a template, given its name column and identity key.

        When the sort is by name, the sort column leads the grouping. That
        is a no-op semantically — printing_id is the primary key and so
        functionally determines card_name, meaning the finer key groups
        exactly the same rows — but it is what lets one index scan satisfy
        the grouping and the ordering at once. Denormalising without this
        measured no better than not denormalising at all (2.4 s vs 2.7 s);
        with it, 8.8 ms.
        """
        cols = list(key_cols)
        if sorting_by_name:
            cols.insert(0, name_col)
        return "GROUP BY " + ", ".join(cols)

    def _collection_sort_index() -> str:
        """The index hint the collection-driven page query needs, if any.

        idx_collection_card_name carries the owned template's entire ORDER
        BY and GROUP BY, but SQLite will not choose it on its own: every one
        of these queries constrains c.status (the default adds
        `status IN ('owned','ordered')` when the query does not), and with
        **no sqlite_stat1** — nothing in this app runs ANALYZE — the planner
        guesses that IN term is selective and takes idx_collection_status,
        paying a temp B-tree over the whole result instead. Measured on
        110,018 printings / 121,020 owned copies with the column and index
        in place but no hint: 2.3 s, still on idx_collection_status. With
        the hint: 6.6 s -> 28 ms for the first page, 6.1 s -> 2.5 s at
        offset 50,000, 12.5 s -> 50 ms for expand=copies.

        Only when the sort is by name: for any other sort this index orders
        by the wrong thing, and the planner's own choice is the right one.

        **This is not free for every query.** An ordered scan pays for
        itself because LIMIT stops it early; a filter selective enough that
        250 matches are spread across the whole collection makes it walk the
        lot in name order, which is random access into `collection` and
        `printings` where the old plan walked rowid order — `s:lci` measured
        630 ms -> 1.2 s. That is inside the band a filtered search already
        cost (`r:mythic` was 1.1 s before, and is 112 ms now), and the
        alternative on this template is the whole-result sort that made the
        unfiltered page unusable. A unary `+` on the status term instead of
        this hint was measured too: same first page, but it leaves the
        planner free to fall back at depth (6.2 s at offset 50,000, against
        2.5 s here), so it buys a little on the selective-filter case and
        loses the paging case.
        """
        return " INDEXED BY idx_collection_card_name" if sorting_by_name else ""

    # Conditional JOINs from the search engine. Every template joins the
    # holders (deck, cube, binder, box, order) itself.
    needs_wishlist_join = compiled and compiled.needs_wishlist_join

    def _build_extra_joins(*, enrich: str = "full") -> str:
        """enrich: "full" for the page, "prices" for the totals, "none" for the count."""
        joins = []
        if needs_wishlist_join:
            joins.append(
                "LEFT JOIN wishlist _wl ON _wl.oracle_id = card.oracle_id AND _wl.fulfilled_at IS NULL"
            )
        if enrich == "full":
            joins.extend(_ENRICH_JOINS)
        elif enrich == "prices":
            # The totals need a price per row and nothing else. Dropping the
            # ck_url join drops its correlated scalar subquery, which runs
            # once per row of the whole result: 2.6 s -> 1.0 s on 109,976.
            joins.extend(_ENRICH_PRICE_JOINS)
        return "\n                ".join(joins)

    # Counts the printings alone, where the rows can be counted that way.
    printings_count_sql = None
    # A price floor, where nothing else finds printings by an index: the price
    # is then the narrowest condition, and its index is where rows with no copy
    # are found from. It holds for those rows only.
    floors = compiled.price_floors if compiled and not compiled.narrows and not card_pairs else []
    floor_sql = "".join(f"{price_column} {op} ? AND " for op, _ in floors)
    floor_params = [number for _, number in floors]
    if card_pairs or include_unowned or mixed:
        # LEFT JOIN template: shared-link cards, is:unowned queries, and a
        # search that includes unowned cards by the person's setting. The last
        # keeps the owned template's rows, so its identity is that one's (and a
        # copy's, for expand=copies).
        key_cols = ("p.printing_id",)
        identity = ("printing_id",)
        row_columns = key_columns = ""
        if mixed:
            key_cols += ("c.finish", "c.condition", "c.status")
            identity += ("finish", "condition", "status")
            key_columns = ", c.finish, c.condition, c.status"
            row_columns = _GROUP_PLACE_COLUMNS
            if expand_copies:
                key_cols += ("c.id",)
                identity += ("collection_id",)
                key_columns += ", c.id AS collection_id"
                row_columns += "c.id as collection_id,"
        select_sql = f"""
            SELECT
                card.oracle_id, card.name, card.type_line, card.mana_cost, card.cmc,
                card.colors, card.color_identity,
                p.set_code, s.set_name, p.collector_number, p.rarity,
                p.printing_id, p.image_uri, p.artist,
                p.frame_effects, p.border_color, p.full_art, p.promo,
                p.promo_types, p.finishes,
                p.flavor_name, p.flavor_text,
                p.layout,
                p.face0_mana_cost as face0_mana,
                p.face1_mana_cost as face1_mana,
                -- Ahead of the other MIN/MAXes: the bare c.finish follows the last one.
                {_GROUP_ORDER_COLUMNS},
                c.finish, c.condition, {_GROUP_STATUS} as status,
                {_GROUP_HOLDER_KEY} as holder_key,
                {_GROUP_HOLDER_NAME} as holder_name,
                COALESCE(COUNT(DISTINCT c.id), 0) as qty,
                MAX(c.acquired_at) as acquired_at,
                CASE WHEN c.id IS NOT NULL THEN 1 ELSE 0 END as owned,
                {row_columns}
                {_ENRICH_COLUMNS}
        """
        def _body(
            joins: str, *, copies_only: bool = False, agg_select: str = "",
            index_hint: str = "", group_by: str = _group_by("p.card_name", *key_cols),
            prefilter: str = "", drive: str = "", no_copies: bool = False,
        ) -> str:
            """drive: "printings" keeps printings the outer loop, so that an
            index of theirs gives the order; "cards" and "copies" start there.
            no_copies: `collection` is not read at all."""
            collection_join = "JOIN" if copies_only else "LEFT JOIN"
            # Under the setting a sold or lost copy is no copy, and the sums are
            # of what is owned.
            held = f" AND {_HELD}" if mixed or (preferred and copies_only) else ""
            keep = _keep_join if not agg_select else _aggregate_body_joins(
                agg_select, where_sql, joins, groups=True
            )
            join = "CROSS JOIN" if drive else "JOIN"
            card_join = keep('card', f'{join} cards card ON p.oracle_id = card.oracle_id')
            source = "printings p"
            on_copy = f"{collection_join} collection c{index_hint} ON p.printing_id = c.printing_id{held}"
            if drive == "cards":
                source = "cards card CROSS JOIN printings p ON p.oracle_id = card.oracle_id"
                card_join = ""
            elif drive == "copies":
                source = f"collection c CROSS JOIN printings p ON p.printing_id = c.printing_id{held}"
                on_copy = ""
            if no_copies:
                on_copy = ""
            return f"""
            FROM {source}
            {card_join}
            {keep('s', f'{join} sets s ON p.set_code = s.set_code')}
            {on_copy}
            {keep('o', 'LEFT JOIN orders o ON c.order_id = o.id')}
            {keep('dc', 'LEFT JOIN deck_cards dc ON dc.collection_id = c.id')}
            {keep('d', 'LEFT JOIN decks d ON dc.deck_id = d.id')}
            {keep('b', 'LEFT JOIN binders b ON c.binder_id = b.id')}
            {keep('bx', 'LEFT JOIN boxes bx ON c.box_id = bx.id')}
            {keep('cu', _CUBE_JOINS)}
            {joins}
            WHERE {prefilter}({where_sql}) /*SEEK_W*/
            {group_by} /*SEEK_H*/
        """
        agg_qty_sql = "COALESCE(COUNT(DISTINCT c.id), 0)"
        agg_select_sql = f"{agg_qty_sql} as qty, {display_price_sql} as price"
        one_row = f"GROUP BY {', '.join(key_cols)}"
        body_sql = _body(_build_extra_joins(), group_by=one_row)
        # A clause about the card alone finds its printings from the cards.
        prefilter, prefilter_params = "", []
        if compiled and compiled.card_where_sql and not from_friend:
            prefilter = (
                "p.oracle_id IN (SELECT card.oracle_id FROM cards card"
                f" WHERE {compiled.card_where_sql}) AND "
            )
            prefilter_params = compiled.card_params
        # An index on the clauses finds fewer rows than a walk in name order reads.
        narrows = bool(card_pairs) or compiled.narrows
        # A clause about the card is tried once a card when the cards drive.
        count_from_cards = bool(prefilter) and not card_pairs
        count_params = [] if count_from_cards else prefilter_params
        # The + keeps the order of the grouping from choosing an index in the
        # price floor's place.
        found_by = one_row
        if floor_sql and requires_unowned:
            prefilter, prefilter_params = floor_sql, floor_params
            count_params, narrows, found_by = floor_params, True, "GROUP BY +p.printing_id"
        count_shape = {
            "agg_select": _COUNT_SELECT,
            "prefilter": "" if count_from_cards else prefilter,
            "drive": "cards" if count_from_cards else "",
        }
        count_body_sql = _body(_build_extra_joins(enrich="none"), group_by=found_by, **count_shape)
        # Grouping every match to count it costs most of a broad search. A
        # printing nobody holds is one row, so where no clause reads a copy
        # (a `price:` one does, by its finish) the rows are the printings, plus
        # what the held copies add to theirs. A wishlist can match a printing
        # twice, so it is counted by the grouping.
        if mixed and not needs_wishlist_join and not _OF_A_COPY.search(
            where_sql + _build_extra_joins(enrich="none")
        ):
            printings_count_sql = "SELECT COUNT(*) " + _body(
                _build_extra_joins(enrich="none"), group_by="", no_copies=True, **count_shape,
            )
        # The sums range over copies, and this is the one template whose
        # rows need not have one: a card you do not own is a row here with
        # qty 0, so it adds 0 to total_qty and 0 to total_value whatever it
        # would have been priced at. Inner-joining the copies drops those
        # rows before the price joins are reached rather than pricing
        # 109,976 of them to add zero. See the aggregates below.
        totals_body_sql = _body(
            _build_extra_joins(enrich="prices"),
            copies_only=True,
            agg_select=agg_select_sql,
            # Only where a row is one finish: elsewhere the price of a row
            # with several copies follows the order they are read in.
            **({"group_by": one_row, "drive": "copies"} if mixed else {}),
        )
        # ...and so `total` cannot be counted off it: the rows it drops are
        # exactly the ones an is:unowned result is made of.
        totals_body_spans_result = False
        places_sql = f"""
            SELECT {", ".join(key_cols)}, {_HOLDER_KEY} as holder_key,
                   MIN({_HOLDER_NAME}) as holder_name, COUNT(DISTINCT c.id) as qty
        """ + _body(
            _build_extra_joins(enrich="none"), copies_only=True,
            index_hint=" INDEXED BY idx_collection_printing",
            group_by=f"{one_row}, holder_key",
        ).replace("/*SEEK_W*/", "AND p.printing_id IN (SELECT value FROM json_each(?))")
        order_sql = _order_by(
            "p.card_name", *key_cols,
            location=_GROUP_HOLDER_NAME, status="c.status" if mixed else _GROUP_STATUS,
        )
    elif expand_copies:
        # One row per collection entry (for deck builder picker)
        select_sql = f"""
            SELECT
                card.oracle_id, card.name, card.type_line, card.mana_cost, card.cmc,
                card.colors, card.color_identity,
                p.set_code, s.set_name, p.collector_number, p.rarity,
                p.printing_id, p.image_uri, p.artist,
                p.frame_effects, p.border_color, p.full_art, p.promo,
                p.promo_types, p.finishes,
                p.flavor_name, p.flavor_text,
                p.layout,
                p.face0_mana_cost as face0_mana,
                p.face1_mana_cost as face1_mana,
                c.finish, c.condition, c.status,
                {_HOLDER_KEY} as holder_key,
                {_HOLDER_NAME} as holder_name,
                c.id as collection_id,
                1 as qty,
                c.acquired_at,
                c.order_id,
                o.seller_name as order_seller,
                o.order_number as order_number,
                o.order_date as order_date,
                c.purchase_price,
                dc.deck_id, dc.zone as deck_zone, c.binder_id,
                d.name as deck_name,
                b.name as binder_name,
                c.box_id, bx.name as box_name,
                hc.cube_id, cu.name as cube_name,
                {_ENRICH_COLUMNS}
        """
        def _body(joins: str, *, index_hint: str = "", agg_select: str = "") -> str:
            # groups=False: this template pages one row per deck_cards row,
            # so an aggregate over it has to keep the join that makes them.
            keep = _keep_join if not agg_select else _aggregate_body_joins(
                agg_select, where_sql, joins, groups=False
            )
            return f"""
            FROM collection c{index_hint}
            JOIN printings p ON c.printing_id = p.printing_id
            {keep('card', 'JOIN cards card ON p.oracle_id = card.oracle_id')}
            {keep('s', 'JOIN sets s ON p.set_code = s.set_code')}
            {keep('o', 'LEFT JOIN orders o ON c.order_id = o.id')}
            {keep('dc', 'LEFT JOIN deck_cards dc ON dc.collection_id = c.id')}
            {keep('d', 'LEFT JOIN decks d ON dc.deck_id = d.id')}
            {keep('b', 'LEFT JOIN binders b ON c.binder_id = b.id')}
            {keep('bx', 'LEFT JOIN boxes bx ON c.box_id = bx.id')}
            {keep('cu', _CUBE_JOINS)}
            {joins}
            WHERE ({where_sql}) /*SEEK_W*/
        """
        agg_qty_sql = "1"
        agg_select_sql = f"{agg_qty_sql} as qty, {display_price_sql} as price"
        body_sql = _body(
            _build_extra_joins(),
            index_hint=_collection_sort_index(),
        )
        count_body_sql = _body(
            _build_extra_joins(enrich="none"),
            agg_select=_COUNT_SELECT,
        )
        totals_body_sql = _body(
            _build_extra_joins(enrich="prices"),
            agg_select=agg_select_sql,
        )
        # No GROUP BY on this template: one row per collection entry, so
        # c.id (plus dc.id, which the deck join can duplicate it by) is what
        # identifies a row.
        order_sql = _order_by(
            "c.card_name", "c.printing_id", "c.id", "dc.id",
            location=_HOLDER_NAME, status="c.status",
        )
        totals_body_spans_result = True
    else:
        # Default: aggregated, one row per (printing, finish, condition, status)
        select_sql = f"""
            SELECT
                card.oracle_id, card.name, card.type_line, card.mana_cost, card.cmc,
                card.colors, card.color_identity,
                p.set_code, s.set_name, p.collector_number, p.rarity,
                p.printing_id, p.image_uri, p.artist,
                p.frame_effects, p.border_color, p.full_art, p.promo,
                p.promo_types, p.finishes,
                p.flavor_name, p.flavor_text,
                p.layout,
                p.face0_mana_cost as face0_mana,
                p.face1_mana_cost as face1_mana,
                c.finish, c.condition, c.status,
                {_GROUP_HOLDER_KEY} as holder_key,
                {_GROUP_HOLDER_NAME} as holder_name,
                COUNT(DISTINCT c.id) as qty,
                MAX(c.acquired_at) as acquired_at,
                {_GROUP_ORDER_COLUMNS},
                {_GROUP_PLACE_COLUMNS}
                {_ENRICH_COLUMNS}
        """
        # Every key column is read off `collection`, never off `printings`:
        # they are the same values by the join, but only the collection copy
        # is what idx_collection_card_name indexes, and SQLite will not
        # cross the join to prove p.printing_id is c.printing_id.
        owned_key = ("c.printing_id", "c.finish", "c.condition", "c.status")

        def _body(
            joins: str, *, index_hint: str = "", agg_select: str = "",
            group_by: str = _group_by("c.card_name", *owned_key),
        ) -> str:
            keep = _keep_join if not agg_select else _aggregate_body_joins(
                agg_select, where_sql, joins, groups=True
            )
            return f"""
            FROM collection c{index_hint}
            JOIN printings p ON c.printing_id = p.printing_id
            {keep('card', 'JOIN cards card ON p.oracle_id = card.oracle_id')}
            {keep('s', 'JOIN sets s ON p.set_code = s.set_code')}
            {keep('o', 'LEFT JOIN orders o ON c.order_id = o.id')}
            {keep('dc', 'LEFT JOIN deck_cards dc ON dc.collection_id = c.id')}
            {keep('d', 'LEFT JOIN decks d ON dc.deck_id = d.id')}
            {keep('b', 'LEFT JOIN binders b ON c.binder_id = b.id')}
            {keep('bx', 'LEFT JOIN boxes bx ON c.box_id = bx.id')}
            {keep('cu', _CUBE_JOINS)}
            {joins}
            WHERE ({where_sql}) /*SEEK_W*/
            {group_by} /*SEEK_H*/
        """
        # The hint goes on the page query alone. The count and the totals
        # have no ORDER BY, so for them this index is just a scan of every
        # collection row in an order nothing asked for.
        agg_qty_sql = "COUNT(DISTINCT c.id)"
        agg_select_sql = f"{agg_qty_sql} as qty, {display_price_sql} as price"
        body_sql = _body(
            _build_extra_joins(),
            index_hint=_collection_sort_index(),
        )
        count_body_sql = _body(
            _build_extra_joins(enrich="none"),
            agg_select=_COUNT_SELECT,
        )
        totals_body_sql = _body(
            _build_extra_joins(enrich="prices"),
            agg_select=agg_select_sql,
        )
        identity = ("printing_id", "finish", "condition", "status")
        places_sql = f"""
            SELECT {", ".join(owned_key)}, {_HOLDER_KEY} as holder_key,
                   MIN({_HOLDER_NAME}) as holder_name, COUNT(DISTINCT c.id) as qty
        """ + _body(
            _build_extra_joins(enrich="none"),
            index_hint=" INDEXED BY idx_collection_printing",
            group_by=f"GROUP BY {', '.join(owned_key)}, holder_key",
        ).replace("/*SEEK_W*/", "AND c.printing_id IN (SELECT value FROM json_each(?))")
        order_sql = _order_by(
            "c.card_name", *owned_key,
            location=_GROUP_HOLDER_NAME, status="c.status",
        )
        totals_body_spans_result = True

    # order_sql stays per-template: the tiebreak is that template's row
    # identity, and it differs (the GROUP BY key, or c.id/dc.id per copy).
    # It is kept out of body_sql so the COUNT below does not sort.
    #
    # LIMIT/OFFSET are bound parameters, never formatted into the SQL.
    #
    # A cursor replaces OFFSET: the page query seeks past the sort key of the
    # last row the caller saw, so a deep window costs what the first one does.
    # The key is every ORDER BY term, ending in the template's unique row
    # identity, and it rides in the page's own select list as _k0.._kN.
    template = "unowned" if (card_pairs or include_unowned or mixed) else "copies" if expand_copies else "owned"
    grouped = template != "copies"
    key_exprs = [agg_qty_sql if e == "qty" else e for e in order_exprs]
    fp = page_cursor.fingerprint(
        {k: v for k, v in sorted(params.items()) if k not in ("limit", "offset", "known_total", "cursor")},
        # Which friends are counted can change between pages, and does not
        # refuse the cursor.
        template, ["<group>", *key_exprs[1:]] if friend_group else key_exprs, order_dir,
    )
    # A card nobody owns has no date, condition, quantity, place or status: when
    # the search requires that, such a sort term ties every row and is left out.
    constant = requires_unowned and sort_col in (
        "c.acquired_at", "c.condition", "qty", _LOCATION, _STATUS)

    def _varying(terms: list) -> list:
        """`terms` without that one, which is behind the group term if any."""
        at = int(owned_first)
        return terms[:at] + terms[at + 1:] if constant else terms

    run_exprs = _varying(key_exprs)
    seek_sql, seek_params = "", []
    seek_in_having = False
    if cursor_token:
        try:
            key, cursor_total = page_cursor.decode(cursor_token, fp, len(key_exprs))
        except page_cursor.CursorError as e:
            conn.close()
            return Json({"error": str(e)}, 400)
        offset = 0
        seek_sql, seek_params = page_cursor.seek(run_exprs, _varying(key), order_dir == "DESC")
        # qty, the acquired_at, the holder and the status of a group are
        # properties of the group, not of a row, so a WHERE cannot see them;
        # HAVING can.
        seek_in_having = grouped and not constant and (
            (owned_first and not requires_unowned)
            or sort_col in ("qty", "c.acquired_at", _LOCATION, _STATUS))

    def _seek(body: str) -> str:
        body = body.replace("/*SEEK_W*/", "" if seek_in_having or not seek_sql else f"AND {seek_sql}")
        return body.replace("/*SEEK_H*/", f"HAVING {seek_sql}" if seek_in_having else "")

    key_select = ", " + ", ".join(f"{e} AS _k{i}" for i, e in enumerate(key_exprs))

    # Under the setting, or with friends' cards, a result can hold both, and
    # says how many rows are owned.
    counts_owned = (preferred or friend_search) and template == "unowned"

    @functools.cache
    def _copy_figures():
        """(rows, qty, value, printings) over the result rows that have a copy.
        For the LEFT-JOIN template, whose totals body ranges over copies."""
        owned_rows = "COUNT(*)" if counts_owned else "0"
        printings = "COUNT(DISTINCT printing_id)" if printings_count_sql else "0"
        return conn.execute(
            f"SELECT {owned_rows}, COALESCE(SUM(qty), 0), COALESCE(SUM(qty * price), 0), {printings}"
            f" FROM (SELECT p.printing_id, {agg_select_sql} {totals_body_sql})",
            sql_params,
        ).fetchone()

    @functools.cache
    def _count() -> int:
        count_args = [*(count_params if template == "unowned" else []), *sql_params]
        if printings_count_sql:
            held_rows, _, _, held_printings = _copy_figures()
            printings = conn.execute(printings_count_sql, count_args).fetchone()[0]
            return printings + held_rows - held_printings
        return conn.execute(
            f"SELECT COUNT(*) FROM (SELECT {_COUNT_SELECT} {count_body_sql})", count_args,
        ).fetchone()[0]

    def _walked_page() -> list:
        """The page's row identities, for a result too large to sort whole.

        The rows with no copy are read off an index in the sort's order and
        stop at the page: each sort has one (db/schema.py). A copy changes what
        a row sorts by, so the rows with one are found from `collection`, sorted,
        and merged in. What they cost grows with what is owned.
        """
        desc = order_dir == "DESC"
        ends = f"LIMIT {int(offset) + int(limit)}"
        arms, arm_params = [], []
        columns = ["p.printing_id"]
        if not requires_unowned:
            keys = ", ".join(f"{e} AS _k{i}" for i, e in enumerate(key_exprs))
            ordered = ", ".join(f"_k{i} {order_dir}" for i in range(len(key_exprs)))
            joins = _build_extra_joins(enrich="none")
            joins += "".join(
                f"\n{join}" for join in _ENRICH_PRICE_JOINS
                if any(f"{join.split()[3]}." in e for e in key_exprs) and join not in joins
            )
            body = _seek(_body(joins, group_by=one_row, drive="copies", copies_only=True))
            arms.append(
                f"SELECT p.printing_id{key_columns}, MAX(c.acquired_at) AS acquired_at, {keys}"
                f" {body} ORDER BY {ordered} {ends}"
            )
            arm_params += [*sql_params, *seek_params]
        columns += [f"NULL AS {name}" for name in identity[1:]]

        # The rows with no copy, in the parts the group term splits them into:
        # (its value, who holds them, that clause's values, whether it names
        # the printings). A part that names them starts from them.
        if friend_group:
            held_sql, held_params, named = shown.held_by(friend_group)
            parts = [
                (1, f"AND {held_sql} ", held_params, named),
                (0 if desc else 2, f"AND NOT {held_sql} ", held_params, False),
            ]
        else:
            parts = [(0 if desc else 1, "", [], False)]
        for group, who, who_params, named in parts:
            # With no copy, a term about one is the same on every row, and the
            # price is the printing's own.
            same_as_all = {agg_qty_sql: 0}
            if owned_first:
                same_as_all[key_exprs[0]] = group
            terms, constants = [], {}
            for i, expr in enumerate(key_exprs):
                if expr in same_as_all:
                    constants[i] = same_as_all[expr]
                elif _OF_A_COPY.search(expr):
                    constants[i] = None
                expr = expr.replace(_TCG_PRICE_SQL, "p.price_tcg").replace(_CK_PRICE_SQL, "p.price_ck")
                terms.append(expr)
            # An order by something of the card's is an index on the cards.
            from_cards = not named and any(
                t.startswith("card.") for i, t in enumerate(terms) if i not in constants)
            if from_cards:
                # The + names the walk's own indexes (db/schema.py).
                terms = ["card.name" if t == "p.card_name" else f"+{t}" if t.startswith("card.") else t
                         for t in terms]
            values = ["NULL" if v is None else str(v) for v in (constants.get(i) for i in range(len(terms)))]
            shown = [values[i] if i in constants else t for i, t in enumerate(terms)]
            walked = [(i, t) for i, t in enumerate(terms) if i not in constants]

            seek, params_after = "", []
            if cursor_token:
                # p.printing_id names a row with no copy, so nothing after it counts.
                last = terms.index("p.printing_id")
                start = 0
                while start in constants:
                    seen = (key[start] is not None, key[start])
                    mine = (constants[start] is not None, constants[start])
                    if mine != seen:
                        # Every such row is on one side of the cursor.
                        seek = "" if (mine < seen) == desc else "AND 0"
                        break
                    start += 1
                else:
                    clause, params_after = page_cursor.seek(
                        shown[start:last + 1], key[start:last + 1], desc)
                    seek = f"AND {clause}"

            # The + keeps an index of the order from being walked for named printings.
            index = "+" if named else ""
            ordered = ", ".join(f"{index}{t} {order_dir}" for _, t in walked)
            body = _body(
                _build_extra_joins(enrich="none"),
                group_by=f"GROUP BY {', '.join(t for _, t in walked)}" if needs_wishlist_join else "",
                drive="cards" if from_cards else "printings",
            )
            # A bare word's printings are tested as they come, not looked up first.
            body = body.replace("p.printing_id IN (SELECT", "+p.printing_id IN (SELECT")
            # The price floor starts the walk of that price's own index, and is
            # only tested on any other. Going up, a cursor's bound is the nearer
            # start.
            floor = floor_sql
            if named or walked[0][1] != price_column or (cursor_token and not desc):
                floor = floor.replace(price_column, f"+{price_column}")
            body = body.replace("/*SEEK_W*/", f"AND {floor}c.id IS NULL {who}{seek}")
            keys = ", ".join(f"{e} AS _k{i}" for i, e in enumerate(shown))
            arms.append(
                f"SELECT {', '.join(columns)}, NULL AS acquired_at, {keys} {body} ORDER BY {ordered} {ends}"
            )
            arm_params += [*sql_params, *floor_params, *who_params, *params_after]

        merged = " UNION ALL ".join(f"SELECT * FROM ({arm})" for arm in arms)
        ordered = ", ".join(f"_k{i} {order_dir}" for i in range(len(key_exprs)))
        return [tuple(r[k] for k in identity) for r in conn.execute(
            f"{merged} ORDER BY {ordered} LIMIT ? OFFSET ?", [*arm_params, limit, offset],
        )]

    # How many rows the search has, to choose how its page is found.
    walk = False
    if template == "unowned" and not card_pairs and not from_friend:
        if cursor_token:
            size = cursor_total
        elif offset and known_total is not None:
            size = known_total
        else:
            size = _count()
        walk = size > WALK_ABOVE

    if template == "unowned":
        # Two statements. A result can be most of the catalogue, so the first
        # finds the page's printings, joining only what the search and the sort
        # read; the second makes the lookups a row shows, for those rows alone.
        # MAX(acquired_at) picks the copy a price sort reads its finish from.
        if walk:
            page = _walked_page()
        else:
            page_select = f"SELECT p.printing_id{key_columns}, MAX(c.acquired_at) AS acquired_at"
            if "qty" in _varying(order_exprs):
                page_select += f", {agg_qty_sql} AS qty"
            order_by = "ORDER BY " + ", ".join(f"{e} {order_dir}" for e in _varying(order_exprs))
            joins = _build_extra_joins(enrich="none")
            joins += "".join(
                f"\n{join}" for join in _ENRICH_PRICE_JOINS
                if f"{join.split()[3]}." in order_by and join not in joins
            )
            by_name = run_exprs[0] == "p.card_name" and not narrows
            page_body = _seek(_body(
                joins, agg_select=f"{page_select} {order_by}", prefilter=prefilter,
                group_by=f"GROUP BY p.card_name, {', '.join(key_cols)}" if by_name else found_by,
            ))
            page = [tuple(r[k] for k in identity) for r in conn.execute(
                f"{page_select}{page_body}{order_by} LIMIT ? OFFSET ?",
                [*prefilter_params, *sql_params, *seek_params, limit, offset],
            )]
        ids = list(dict.fromkeys(row_key[0] for row_key in page))
        # The seek goes with it: it can leave a row only some of its copies.
        row_body = _seek(body_sql.replace(
            "/*SEEK_W*/", "AND p.printing_id IN (SELECT value FROM json_each(?)) /*SEEK_W*/"))
        found = {tuple(r[k] for k in identity): r for r in conn.execute(
            f"{select_sql}{key_select}{row_body}", [*sql_params, json.dumps(ids), *seek_params],
        )}
        rows = [found[row_key] for row_key in page]
    else:
        rows = conn.execute(
            f"{select_sql}{key_select}{_seek(body_sql)}{order_sql} LIMIT ? OFFSET ?",
            [*sql_params, *seek_params, limit, offset],
        ).fetchall()

    # A short page has already answered how big the result is: the query ran
    # out of rows, so the result ends here. That covers every query whose
    # result fits in one page — which is most of them — for no extra query
    # at all. (Not when the page is empty and the offset is past the end:
    # then the offset says nothing about where the result stopped.)
    short_page = len(rows) < limit and (rows or offset == 0 or bool(cursor_token))

    include_unowned = bool(card_pairs) or include_unowned or mixed
    results = []
    for row in rows:
        mana_cost = row["mana_cost"]
        if not mana_cost:
            face0 = row["face0_mana"] or ""
            face1 = row["face1_mana"] or ""
            if face0 or face1:
                mana_cost = " // ".join(p for p in [face0, face1] if p)
        card = {
            "oracle_id": row["oracle_id"],
            "name": row["flavor_name"] or row["name"],
            "oracle_name": row["name"] if row["flavor_name"] and row["flavor_name"] != row["name"] else None,
            "type_line": row["type_line"],
            "mana_cost": mana_cost,
            "cmc": row["cmc"],
            "colors": row["colors"],
            "color_identity": row["color_identity"],
            "set_code": row["set_code"],
            "set_name": row["set_name"],
            "collector_number": row["collector_number"],
            "rarity": row["rarity"],
            "printing_id": row["printing_id"],
            "image_uri": row["image_uri"],
            "artist": row["artist"],
            "frame_effects": row["frame_effects"],
            "border_color": row["border_color"],
            "full_art": bool(row["full_art"]),
            "promo": bool(row["promo"]),
            "promo_types": row["promo_types"],
            "finishes": row["finishes"],
            "flavor_text": row["flavor_text"] or None,
            "layout": row["layout"] or "normal",
            "finish": row["finish"],
            "condition": row["condition"],
            "status": row["status"],
            "location": _location(row["holder_key"], row["holder_name"]),
            "qty": row["qty"],
            "acquired_at": row["acquired_at"],
            "owned": bool(row["owned"]) if include_unowned else True,
        }
        if "collection_id" in row.keys() and row["collection_id"] is not None:
            card["collection_id"] = row["collection_id"]
        # Deck/binder info
        if "deck_id" in row.keys() and row["deck_id"]:
            card["deck_id"] = row["deck_id"]
            card["deck_zone"] = row["deck_zone"]
            card["deck_name"] = row["deck_name"]
        if "binder_id" in row.keys() and row["binder_id"]:
            card["binder_id"] = row["binder_id"]
            card["binder_name"] = row["binder_name"]
        if "box_id" in row.keys() and row["box_id"]:
            card["box_id"] = row["box_id"]
            card["box_name"] = row["box_name"]
        if "cube_id" in row.keys() and row["cube_id"]:
            card["cube_id"] = row["cube_id"]
            card["cube_name"] = row["cube_name"]
        # Order info
        order_id = row["order_id"] if "order_id" in row.keys() else None
        if order_id:
            card["order_id"] = order_id
            card["order_seller"] = row["order_seller"]
            card["order_number"] = row["order_number"]
            card["order_date"] = row["order_date"]
            card["purchase_price"] = row["purchase_price"]
        # Prices and ck_url come from the main query's enrichment joins
        # (_ENRICH_COLUMNS); the JSON payload has always carried prices as
        # strings, so keep formatting them here rather than in SQL.
        card["tcg_price"] = None if row["tcg_price"] is None else str(row["tcg_price"])
        card["ck_price"] = None if row["ck_price"] is None else str(row["ck_price"])
        card["ck_url"] = row["ck_url"]
        results.append(card)

    # A result that can hold unowned cards, or that asks for friends', marks
    # the rows a friend holds.
    if friend_search or include_unowned:
        marks = shown.marks(
            list(dict.fromkeys(c["printing_id"] for c in results)),
            compiled.shown_friends if compiled else [])
        for card in results:
            if card["printing_id"] in marks:
                card["friends"] = marks[card["printing_id"]]

    # The per-copy template has one holder a row, so it is never mixed.
    if grouped:
        _add_places(conn, results, places_sql, sql_params, identity)

    # total, total_qty and total_value all describe the whole result rather
    # than the page, and none of them can be summed from the page: the client
    # fetches windows as it scrolls, so a page-scoped aggregate would climb
    # as the user scrolled — a collection value that grows while you look at
    # it is worse than none. Priced the same way the table is
    # (display_price_sql), so the status line agrees with the price column
    # beside it.
    #
    # total_qty/total_value are computed on the first window only (de-962).
    # They describe the result, not the window, so every later window used to
    # recompute a number the client already had — measured at 1.0 s of the
    # 1.5 s a scroll fetch cost once the page query itself was fixed. The
    # value on screen still never moves, because the client reads them once
    # and keeps them; the keys are simply absent from later windows rather
    # than being present and stale.
    #
    # `total` is on every window: the deck page's card picker (deck.js) says how
    # many matches it read from, and a caller that opens a window cold would
    # have no way to learn the size of what it is walking. It is instead the
    # one figure a client can hand back — see `known_total` below.
    totals_in_hand = short_page and offset == 0
    price_key = "ck_price" if first_source == "ck" else "tcg_price"
    aggregates = {}

    if cursor_token:
        # The cursor carried the total from the window that issued it.
        total = cursor_total
    elif totals_in_hand:
        # The page is the whole result, so the rows in hand are the answer.
        total = len(results)
        aggregates["total_qty"] = sum(c.get("qty") or 0 for c in results)
        # float() here and on both SQL paths, so the key's JSON type does
        # not depend on what the result held. Python sums an empty result to
        # an integer 0, and SQLite's COALESCE(SUM(...), 0) returns one when
        # no row carried a price; without this, those responses send `0`
        # where every other response sends `0.0`.
        aggregates["total_value"] = round(float(sum(
            float(c[price_key] or 0) * (c.get("qty") or 0) for c in results
        )), 2)
        if counts_owned:
            aggregates["total_owned"] = sum(
                c["status"] in ("owned", "ordered", "mixed") for c in results)
    elif offset == 0 and totals_body_spans_result:
        # One scan for all three. Counting and summing separately walked the
        # same grouped body twice: 1.4 s against 1.0 s for this, same answer.
        # Still true for the templates that drive from `collection`, where
        # the totals body has a row per result row: re-measured at 792 ms
        # combined against 1,242 ms split, on 15,045 copies.
        agg = conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(qty), 0), COALESCE(SUM(qty * price), 0) FROM ("
            f"SELECT {agg_select_sql} {totals_body_sql})",
            sql_params,
        ).fetchone()
        total = agg[0]
        aggregates["total_qty"] = agg[1]
        aggregates["total_value"] = round(float(agg[2]), 2)
    elif offset == 0:
        # The is:unowned template's totals body ranges over copies, not over
        # result rows, so it cannot also answer `total` — the rows it drops
        # are exactly the ones the query is about. Two statements, and both
        # are cheaper than the one they replace: the sums no longer price
        # 109,976 rows to add zero, and the count carries no price joins.
        # Measured on 109,976 rows: 7,271 ms combined against 2,515 ms for
        # the pair, of which the sums are under a millisecond.
        # A row of this body is a row of the result that has a copy.
        agg = (0, 0, 0) if requires_unowned else _copy_figures()
        aggregates["total_qty"] = agg[1]
        aggregates["total_value"] = round(float(agg[2]), 2)
        if counts_owned:
            aggregates["total_owned"] = agg[0]
        total = _count()
    elif short_page:
        total = offset + len(rows)
    elif known_total is not None:
        # The caller already has the count and sent it back, so nothing is
        # counted (de-j9b). Only this branch honours it: the three above
        # each get the number free from work this request is doing anyway —
        # window 0's single scan, or a short page that ends the walk — and a
        # count this request derived beats one it was told.
        total = known_total
    else:
        # Count the body, which carries the GROUP BY and so counts groups,
        # matching what the page returns. The enrichment joins are left out:
        # a COUNT has no columns to enrich, and each of them matches at most
        # one row, so they cannot change the count either.
        total = _count()

    # Every row of such a result that is not owned is one only friends hold.
    if friend_search and "total_owned" in aggregates:
        aggregates["total_friends"] = total - aggregates["total_owned"]

    conn.close()
    # Present whenever a full page ended the window; absent once the result
    # has run out. Offset callers get one too, so they can switch mid-walk.
    next_cursor = None
    if len(rows) == limit:
        last = rows[-1]
        next_cursor = page_cursor.encode(
            fp, [last[f"_k{i}"] for i in range(len(key_exprs))], total
        )
    return Json(
        {
            "rows": results,
            "total": total,
            **aggregates,
            "limit": limit,
            "offset": offset,
            "next_cursor": next_cursor,
        }
    )


def collection_growth(get_conn, params: dict, me: str | None = None):
    """Return daily (count, tcg_value, ck_value) series for the filtered collection.

    Mirrors the search-filter parsing in `/api/collection`. A query is
    aggregated day by day inside SQLite; the *unfiltered* series is instead
    read out of the materialized `collection_value_history` table, which is
    O(days) rather than O(price rows the collection has ever had).

    The two are separate branches on "was a query supplied?", not a fast path
    that falls back — there is one table and a filter would need a different
    one, so a filtered request never consults it and never has a miss to
    recover from. The unfiltered branch only reads: the lake's valuation is
    the table's one writer. It answers with what is stored, plus `written_at`
    (when that was, null if never) and `behind` (the collection, the prices or
    the day have moved since).

    `?range=` is the window length in days (0 / absent = full history). The
    window is the last `range` days ending today (on the stored series, ending
    on its last day); it is clamped to the first
    acquisition, so asking for more days than the collection has is the same
    as asking for everything. The series is cumulative and every point is
    absolute, so a windowed response is bit-identical to the corresponding
    slice of the full-history response — which is also what lets the stored
    full history serve a windowed request by slicing.

    Prices forward-fill: the most recent known price <= D is used, including
    observations from before the window. Cards with no price on/before D
    contribute 0 to value but still count.

    Response: {"dates": ["YYYY-MM-DD", ...], "counts": [...],
               "tcg_values": [...], "ck_values": [...], "earliest": "..."}
    `earliest` is the first acquisition in the whole filtered collection,
    independent of the window, so the UI can size its range pills.
    """
    from mtg_collector.db import growth
    from mtg_collector.search import (
        PRICE_EXPR,
        SearchError,
        compile_query,
        parse_query,
    )

    # Stripped, so a query bar holding nothing but spaces is the unfiltered
    # case it renders as rather than a filter that happens to match all.
    q = params.get("q", [""])[0].strip()
    tz = params.get("tz", [""])[0] or None
    range_days = int(params.get("range", ["0"])[0] or 0)

    where_sql = "1=1"
    sql_params: list = []
    compiled = None
    conn = get_conn()
    if q:
        # friend: keeps the chart to the cards of the person's own that a friend
        # has; no friend's card is ever in it.
        shown = friends_cards.CollectionSearch(conn, me)
        try:
            ast = parse_query(q)
            compiled = compile_query(ast, tz=tz, friends=lambda name: shown.clause(name)[:2])
            where_sql = compiled.where_sql
            sql_params = list(compiled.params)
            if compiled.include_friends:
                friends.require_sharing()
        except SearchError as e:
            conn.close()
            return Json({"error": str(e), "position": e.position}, 400)
        except friends.FriendsRefused as e:
            conn.close()
            return Json({"error": str(e)}, 400)

    # is:unowned makes no sense for a growth chart — ignore.
    if compiled and compiled.include_unowned:
        conn.close()
        return Json(dict(growth.EMPTY_SERIES))

    # Match /api/collection's status default
    has_status = compiled and compiled.has_status_filter
    if not has_status:
        if where_sql == "1=1":
            where_sql = growth.UNFILTERED_WHERE
        else:
            where_sql = f"{growth.UNFILTERED_WHERE} AND ({where_sql})"

    try:
        # Conditional joins (mirrors /api/collection's default template —
        # the collection-anchored one, since growth is always about owned
        # rows). `price:` is resolved to the displayed price the same way,
        # so the chart and the table describe the same cards: a join that
        # pinned neither source nor the copy's finish selected on whichever
        # price any source happened to publish (de-fb1).
        extra_joins = []
        if compiled and compiled.needs_price_join:
            _, display_price_sql, display_price_joins = _display_price(conn)
            where_sql = where_sql.replace(PRICE_EXPR, display_price_sql)
            extra_joins.extend(display_price_joins)
        if compiled and compiled.needs_wishlist_join:
            extra_joins.append(
                "LEFT JOIN wishlist _wl ON _wl.oracle_id = card.oracle_id AND _wl.fulfilled_at IS NULL"
            )
        extra_joins_sql = "\n            ".join(extra_joins)

        if q:
            result = growth.compute_series(
                conn,
                where_sql=where_sql,
                params=sql_params,
                extra_joins_sql=extra_joins_sql,
                range_days=range_days,
            )
        else:
            result = growth.read_history(conn, range_days)
    finally:
        conn.close()

    return Json(result)


def offered_finish(conn, printing_id: str, finish: str | None) -> str:
    """The finish a copy of a printing gets: the one asked for, or its only one.

    Raises ValueError with the refusal. Shared by POST /api/collection,
    PUT /api/collection/<id> and the /mcp tools that add or correct a copy,
    so all of them refuse in the same words.
    """
    from mtg_collector.db.models import PrintingRepository

    printing = PrintingRepository(conn).get(printing_id)
    if printing is None:
        raise ValueError(f"unknown printing_id {printing_id!r}")
    finishes = printing.finishes
    if finish is None:
        if len(finishes) != 1:
            raise ValueError(
                f"printing {printing_id!r} offers several finishes; say which with finish: "
                f"{finishes}")
        return finishes[0]
    if finish not in finishes:
        raise ValueError(
            f"finish {finish!r} is not offered by printing {printing_id!r}; "
            f"available: {finishes}")
    return finish


def update_copy_entry(conn, entry, data: dict) -> None:
    """Correct a copy's printing, condition, finish and purchase price. Does not commit.

    Partial: only the keys in ``data`` change. Raises ValueError with the
    refusal. Shared by PUT /api/collection/<id> and the /mcp `update_copy` tool.
    """
    from mtg_collector.db.models import CollectionRepository, PrintingRepository
    from mtg_collector.utils import CONDITIONS

    if "printing_id" in data:
        if PrintingRepository(conn).get(data["printing_id"]) is None:
            raise ValueError(f"unknown printing_id {data['printing_id']!r}")
        entry.printing_id = data["printing_id"]
    if "condition" in data:
        if data["condition"] not in CONDITIONS:
            raise ValueError(
                f"invalid condition {data['condition']!r}; "
                f"expected one of: {', '.join(CONDITIONS)}")
        entry.condition = data["condition"]
    if "finish" in data:
        if data["finish"] is None:
            raise ValueError("finish cannot be cleared")
        entry.finish = offered_finish(conn, entry.printing_id, data["finish"])
    elif "printing_id" in data:
        # The page's "Change printing" sends no finish. As on add, a printing
        # with one finish has that one; otherwise the copy's must be offered.
        only = PrintingRepository(conn).get(entry.printing_id).finishes
        entry.finish = offered_finish(
            conn, entry.printing_id, only[0] if len(only) == 1 else entry.finish)
    if "purchase_price" in data:
        entry.purchase_price = data["purchase_price"]
    CollectionRepository(conn).update(entry)


def collection_update(get_conn, entry_id: int, data: dict):
    """Update a collection entry (partial update)."""
    from mtg_collector.db.models import CollectionRepository
    from mtg_collector.db.schema import init_db
    conn = get_conn()
    try:
        init_db(conn)
        entry = CollectionRepository(conn).get(entry_id)
        if entry is None:
            return Json({"error": "Not found"}, 404)
        try:
            update_copy_entry(conn, entry, data)
        except ValueError as e:
            return Json({"error": str(e)}, 400)
        conn.commit()
    finally:
        conn.close()
    return Json({"ok": True})


def copy_history(conn, collection_id: int) -> dict:
    """A copy's status history, movement history, and the two merged by time.

    Shared by GET /api/collection/<id>/history and the /mcp `get_copy_history` tool.
    """
    from mtg_collector.db.models import CollectionRepository

    # Status history
    status_rows = conn.execute(
        "SELECT * FROM status_log WHERE collection_id = ? ORDER BY changed_at, id",
        (collection_id,),
    ).fetchall()
    status_history = [
        {"type": "status", "id": r["id"], "collection_id": r["collection_id"],
         "from_status": r["from_status"], "to_status": r["to_status"],
         "changed_at": r["changed_at"], "note": r["note"]}
        for r in status_rows
    ]
    # The first entry says where the copy came from.
    if status_history:
        source = CollectionRepository(conn).origin_of(collection_id)["source"]
        if source:
            status_history[0]["note"] = source["name"]

    # Movement history
    movement_history = [
        dict(row, type="movement")
        for row in CollectionRepository(conn).get_movement_history(collection_id)
    ]

    # Combined chronological
    combined = sorted(
        status_history + movement_history,
        key=lambda x: (x["changed_at"], x["id"]),
    )

    return {
        "status_history": status_history,
        "movement_history": movement_history,
        "combined": combined,
    }


def collection_history(get_conn, collection_id: int):
    """Return combined status + movement history for a collection entry."""
    from mtg_collector.db.schema import init_db
    conn = get_conn()
    init_db(conn)
    history = copy_history(conn, collection_id)
    conn.close()
    return Json(history)


def collection_copies(get_conn, params: dict):
    """Return per-copy data for a card (by printing_id + optional filters)."""
    from mtg_collector.db.models import CollectionRepository
    from mtg_collector.db.schema import init_db

    printing_id = params.get("printing_id", [""])[0]
    if not printing_id:
        return Json({"error": "printing_id required"}, 400)

    finish = params.get("finish", [""])[0] or None
    condition = params.get("condition", [""])[0] or None
    status = params.get("status", [""])[0] or None

    conn = get_conn()
    init_db(conn)

    repo = CollectionRepository(conn)
    copies = repo.get_copies(printing_id, finish=finish, condition=condition, status=status)
    conn.close()
    return Json(copies)


def collection_receive(get_conn, collection_id: int):
    """Receive a single ordered card (flip ordered -> owned)."""
    from mtg_collector.db.models import CollectionRepository
    from mtg_collector.db.schema import init_db
    conn = get_conn()
    try:
        init_db(conn)
        repo = CollectionRepository(conn)
        ok = repo.receive_card(collection_id)
        conn.commit()
    finally:
        conn.close()
    return Json({"received": 1 if ok else 0})


# The most copies one add may make; the /mcp `add_copy` schema states the same.
MAX_ADD_QTY = 1000


def add_copy_entry(conn, entry) -> dict:
    """Insert one copy and fulfil one matching wishlist row. Does not commit.

    Shared by POST /api/collection and the /mcp `add_copy` tool.
    """
    from mtg_collector.db.models import CollectionRepository, WishlistRepository

    printing_id = entry.printing_id
    new_id = CollectionRepository(conn).add(entry)

    # Auto-fulfill matching wishlist entry
    fulfilled_wishlist_id = None
    wishlist_repo = WishlistRepository(conn)
    # Check for a printing-specific wishlist entry first
    row = conn.execute(
        "SELECT id FROM wishlist WHERE printing_id = ? AND fulfilled_at IS NULL LIMIT 1",
        (printing_id,),
    ).fetchone()
    if row:
        wishlist_repo.fulfill(row["id"])
        fulfilled_wishlist_id = row["id"]
    else:
        # Check for an oracle-level wishlist entry
        row = conn.execute(
            """SELECT w.id FROM wishlist w
               JOIN printings p ON p.oracle_id = w.oracle_id
               WHERE p.printing_id = ? AND w.printing_id IS NULL
                 AND w.fulfilled_at IS NULL LIMIT 1""",
            (printing_id,),
        ).fetchone()
        if row:
            wishlist_repo.fulfill(row["id"])
            fulfilled_wishlist_id = row["id"]

    result = {"id": new_id}
    if fulfilled_wishlist_id is not None:
        result["fulfilled_wishlist_id"] = fulfilled_wishlist_id
    return result


def collection_add(get_conn, data: dict):
    """Add copies of a printing to the collection manually.

    `finish` must be one the printing offers, and may be left out only when it
    offers one (`offered_finish`).  `qty` (default 1) adds that many identical
    copies in one transaction; `ids` are theirs and `id` is the first.

    An optional `batch` descriptor — `{batch_uuid, batch_type, name,
    set_code}` — files the new copy under a batch, creating that batch on
    the first add that carries the uuid and joining it on every later one.
    The binder grid's session batch works this way: browsing posts nothing
    and so creates nothing, and one pip click is still one request.

    `condition` is optional and defaults to Near Mint.  An unrecognised one
    is a 400 rather than a coercion to the default: the binder grid's
    condition select sticks for a whole browsing pass, so silently filing a
    binder of Lightly Played cards as Near Mint would mislabel the lot.
    """
    from mtg_collector.db.models import (
        Batch,
        BatchRepository,
        CollectionEntry,
    )
    from mtg_collector.db.schema import init_db
    from mtg_collector.utils import CONDITIONS

    printing_id = data.get("printing_id", "").strip()
    if not printing_id:
        return Json({"error": "printing_id is required"}, 400)

    finish = data.get("finish")
    qty = data.get("qty", 1)
    if type(qty) is not int or not 1 <= qty <= MAX_ADD_QTY:
        return Json({"error": f"qty must be a whole number from 1 to {MAX_ADD_QTY}"}, 400)
    condition = data.get("condition") or "Near Mint"
    if condition not in CONDITIONS:
        return Json({"error": f"Unknown condition: {condition}"}, 400)
    acquired_at = data.get("acquired_at")
    purchase_price = data.get("purchase_price")
    source = data.get("source", "manual")

    # Both halves of the descriptor are required when it is present: the
    # uuid is the batch's identity, and a missing type would file the copy
    # under the schema's 'corner' default and mislabel it forever.
    batch_spec = data.get("batch")
    if batch_spec is not None:
        batch_uuid = (batch_spec.get("batch_uuid") or "").strip()
        batch_type = (batch_spec.get("batch_type") or "").strip()
        if not batch_uuid:
            return Json({"error": "batch.batch_uuid is required"}, 400)
        if not batch_type:
            return Json({"error": "batch.batch_type is required"}, 400)

    if purchase_price is not None:
        purchase_price = float(purchase_price)

    conn = get_conn()
    try:
        init_db(conn)

        try:
            finish = offered_finish(conn, printing_id, finish)
        except ValueError as e:
            return Json({"error": str(e)}, 400)

        batch_id = None
        batch_repo = BatchRepository(conn)
        if batch_spec is not None:
            batch_id = batch_repo.get_or_create(Batch(
                id=None,
                batch_uuid=batch_uuid,
                name=batch_spec.get("name"),
                batch_type=batch_type,
                set_code=batch_spec.get("set_code"),
            ))

        added = [
            add_copy_entry(conn, CollectionEntry(
                id=None,
                printing_id=printing_id,
                finish=finish,
                condition=condition,
                acquired_at=acquired_at,
                purchase_price=purchase_price,
                source=source,
                batch_id=batch_id,
            ))
            for _ in range(qty)
        ]
        if batch_id is not None:
            batch_repo.increment_card_count(batch_id, qty)

        conn.commit()
    finally:
        conn.close()

    result = {"id": added[0]["id"], "ids": [a["id"] for a in added]}
    fulfilled = [a["fulfilled_wishlist_id"] for a in added if "fulfilled_wishlist_id" in a]
    if fulfilled:
        result["fulfilled_wishlist_id"] = fulfilled[0]
        result["fulfilled_wishlist_ids"] = fulfilled
    if batch_id is not None:
        result["batch_id"] = batch_id
    return Json(result)


def collection_dispose(get_conn, entry_id: int, data: dict):
    """Change a collection entry's status."""
    from mtg_collector.db.models import CollectionRepository
    from mtg_collector.db.schema import init_db

    new_status = data.get("new_status")
    if not new_status:
        return Json({"error": "new_status required"}, 400)

    conn = get_conn()
    try:
        init_db(conn)

        repo = CollectionRepository(conn)
        try:
            repo.change_status(
                entry_id,
                new_status,
                sale_price=data.get("sale_price"),
                note=data.get("note"),
            )
            conn.commit()
        except ValueError as e:
            return Json({"error": str(e)}, 400)
    finally:
        conn.close()
    return Json({"ok": True})


def collection_delete(get_conn, entry_id: int):
    """Hard-delete a collection entry with lineage cleanup."""
    from mtg_collector.db.models import CollectionRepository
    from mtg_collector.db.schema import init_db

    conn = get_conn()
    try:
        init_db(conn)
        repo = CollectionRepository(conn)
        try:
            deleted = repo.delete_with_lineage(entry_id)
            conn.commit()
        except ValueError as e:
            return Json({"error": str(e)}, 400)
    finally:
        conn.close()
    if deleted:
        return Json({"ok": True})
    else:
        return Json({"error": "Not found"}, 404)


def collection_bulk_delete(get_conn, data: dict):
    """Bulk-delete collection entries with lineage cleanup."""
    from mtg_collector.db.models import CollectionRepository
    from mtg_collector.db.schema import init_db

    ids = data.get("ids", [])
    if not ids:
        return Json({"error": "ids array required"}, 400)

    conn = get_conn()
    try:
        init_db(conn)
        repo = CollectionRepository(conn)
        result = repo.bulk_delete(ids)
        conn.commit()
    finally:
        conn.close()
    return Json({
        "deleted": len(result["deleted"]),
        "skipped": len(result["skipped"]),
        "deleted_ids": result["deleted"],
        "skipped_ids": result["skipped"],
    })

# ===== Native routes =====

async def _body(request: Request):
    """The JSON body, or a Json 400 when it is not JSON."""
    try:
        return json.loads(await request.body())
    except json.JSONDecodeError:
        return Json({"error": "Invalid JSON"}, 400)


def create_router(db_path: str) -> APIRouter:
    router = APIRouter()

    get_conn = tenant_opener(db_path)

    # sync handlers run in the threadpool, with the request's context copied,
    # so the tenant binding and the blocking sqlite calls both hold.
    @router.get("/api/collection/{cid:int}/history")
    def history(request: Request, cid: int):
        return respond(request, collection_history(get_conn, cid))

    @router.get("/api/collection/copies")
    def copies(request: Request):
        return respond(request, collection_copies(get_conn, params(request)))

    @router.get("/api/collection/growth")
    def growth(request: Request):
        return respond(request, collection_growth(
            get_conn, params(request), request_tenant_id()))

    @router.get("/api/collection/summary")
    def summary(request: Request):
        with contextlib.closing(get_conn()) as conn:
            return respond(request, Json(collection_summary(conn)))

    @router.get("/api/collection")
    def listing(request: Request):
        return respond(request, collection_list(get_conn, params(request), request_tenant_id()))

    # Legacy alias for /api/collection (24fc389): the same function, so both
    # routes take the same params and cannot drift.
    @router.get("/api/search")
    def search_alias(request: Request):
        return respond(request, collection_list(get_conn, params(request), request_tenant_id()))

    # Where a route takes the segment as text, int() of it refuses a non-number (500).
    # The bare path is the empty segment, refused the same way.
    @router.post("/api/collection/receive")
    @router.post("/api/collection/{cid:path}/receive")
    def receive(request: Request):
        cid = request.path_params.get("cid", "")
        return respond(request, collection_receive(get_conn, int(cid)))

    @router.post("/api/collection")
    async def add(request: Request):
        data = await _body(request)
        if isinstance(data, Json):
            return respond(request, data)
        return respond(request, await run_in_threadpool(collection_add, get_conn, data))

    @router.post("/api/collection/bulk-delete")
    async def bulk_delete(request: Request):
        data = await _body(request)
        if isinstance(data, Json):
            return respond(request, data)
        return respond(request, await run_in_threadpool(collection_bulk_delete, get_conn, data))

    @router.post("/api/collection/dispose")
    @router.post("/api/collection/{entry_id:path}/dispose")
    async def dispose(request: Request):
        data = await _body(request)
        if isinstance(data, Json):
            return respond(request, data)
        return respond(request, await run_in_threadpool(
            collection_dispose, get_conn, int(request.path_params.get("entry_id", "")), data))

    @router.put("/api/collection/{entry_id:int}")
    async def update(request: Request, entry_id: int):
        data = await _body(request)
        if isinstance(data, Json):
            return respond(request, data)
        return respond(request, await run_in_threadpool(collection_update, get_conn, entry_id, data))

    @router.delete("/api/collection/{entry_id:path}")
    def delete(request: Request, entry_id: str):
        if entry_id.startswith("bulk"):
            return respond(request, Json({"error": "Not found"}, 404))
        if params(request).get("confirm", [""])[0] != "true":
            return respond(request, Json({"error": "Must pass ?confirm=true"}, 400))
        return respond(request, collection_delete(get_conn, int(entry_id)))

    return router
