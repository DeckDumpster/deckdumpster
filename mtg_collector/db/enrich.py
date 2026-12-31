"""Display price and Card Kingdom link, expressed as joins on the query that needs them.

Every list of cards this app renders carries the same three derived values: a
Card Kingdom price, a TCGplayer price, and a Card Kingdom product link.  They
used to be gathered by a second pass over the result -- a `WHERE (set_code,
collector_number) IN (...)` and a `WHERE printing_id IN (...)`, each building a
statement whose bound-parameter count was sized by the result set.  On
/api/collection that reached 225,618 parameters against a
SQLITE_MAX_VARIABLE_NUMBER of 250,000 (de-ckq).  Every join below binds zero
parameters and matches at most one row, so neither the SQL text nor the row
cardinality depends on how large the result is.

Two things make each join single-row rather than a fan-out:

  * `latest_prices` has PRIMARY KEY (set_code, collector_number, source,
    price_type), so pinning source and price_type pins the row.
  * `printing_id` is *not* unique in `mtgjson_printings` -- MTGJSON emits one
    row per face of a double-faced card, and both faces carry the same Scryfall
    id with a different Card Kingdom link.  Resolving to a uuid first keeps the
    join single-row, and resolving it the way `PackGenerator.get_ck_url()` does
    -- same index seek, same first row -- is what makes the collection list, the
    deck page and the card detail page link the same card to the same product.

**Which finish to price in is the caller's fact, not this module's**, which is
why every entry point takes a SQL predicate for it.  A list of copies you hold
prices each copy in the finish it was recorded in (`COPY_IS_FOIL`); a list of
printings prices the printing (`PRINTING_IS_FOIL`), because the pocket a binder
view exists to show you is the one you have *not* filled and an unowned
printing has no copy to take a finish from.  Passing the wrong one is not a
formatting difference: it shows a foil card at the nonfoil price.

The query must alias `printings` as `p`, and `collection` as `c` if it uses
`COPY_IS_FOIL` or `ROW_IS_FOIL`.
"""

from typing import List

from mtg_collector.db.mtgjson_faces import front_face_uuid_sql

#: A copy in hand: `collection.finish` records what was actually acquired.
#: Etched prices as foil.
COPY_IS_FOIL = "c.finish IN ('foil', 'etched')"

#: A printing with no copy behind it.  A printing that exists in nonfoil is
#: priced in nonfoil; one that does not (foil-only and etched-only printings,
#: 718 of the 7,645-printing fixture) is priced in foil.
#:
#: `finishes` is a JSON array in a TEXT column, so this is a substring test; no
#: other finish value contains "nonfoil".  The COALESCE is what keeps a NULL
#: `finishes` on the foil side rather than making the whole predicate NULL and
#: silently flipping it.
PRINTING_IS_FOIL = "COALESCE(p.finishes, '') NOT LIKE '%nonfoil%'"

#: A row that may have no copy behind it (a LEFT JOIN onto `collection`): a
#: copy is priced in its own finish, a row without one as its printing is.
ROW_IS_FOIL = f"CASE WHEN c.id IS NULL THEN {PRINTING_IS_FOIL} ELSE {COPY_IS_FOIL} END"

#: Card Kingdom publishes a buylist and a retail price; the buylist wins when
#: present.
CK_PRICE_SQL = "COALESCE(_ck_buy.price, _ck_retail.price)"
TCG_PRICE_SQL = "_tcg.price"


def first_price_source(conn) -> str:
    """The source the `price_sources` setting lists first: the one price a page shows."""
    row = conn.execute("SELECT value FROM settings WHERE key = 'price_sources'").fetchone()
    return (row["value"] if row else "tcg,ck").split(",")[0]


def price_sql(source: str) -> str:
    """The price of `source` ('ck', else TCGplayer) over `enrich_price_joins`."""
    return CK_PRICE_SQL if source == "ck" else TCG_PRICE_SQL


def display_price_sql(conn) -> str:
    """The shown price over `enrich_price_joins`, per the `price_sources` setting."""
    return price_sql(first_price_source(conn))


def _price_row(alias: str, source: str, foil_type: str, plain_type: str, is_foil: str) -> str:
    """The whole `latest_prices` key, for the printing `p`, under `alias`."""
    return (
        f"{alias}.set_code = p.set_code"
        f" AND {alias}.collector_number = p.collector_number"
        f" AND {alias}.source = '{source}'"
        f" AND {alias}.price_type = CASE WHEN {is_foil} THEN '{foil_type}' ELSE '{plain_type}' END"
    )


#: (alias, source, foil price_type, nonfoil price_type) of each price read.
_CK_BUY = ("_ck_buy", "cardkingdom", "buylist_foil", "buylist_normal")
_CK_RETAIL = ("_ck_retail", "cardkingdom", "foil", "normal")
_TCG = ("_tcg", "tcgplayer", "foil", "normal")


def price_lookup_sql(source: str, is_foil: str) -> str:
    """`price_sql` as subqueries, for a WHERE clause: no join of it to reorder.

    A filter on a joined price lets SQLite make the LEFT JOIN an inner one and
    read `latest_prices` ahead of the printings, whole, once a card.
    """
    def one(alias: str, *key: str) -> str:
        alias = f"{alias}_q"
        return (f"(SELECT {alias}.price FROM latest_prices {alias}"
                f" WHERE {_price_row(alias, *key, is_foil)})")

    if source == "ck":
        return f"COALESCE({one(*_CK_BUY)}, {one(*_CK_RETAIL)})"
    return one(*_TCG)


def printing_price_column(source: str) -> str:
    """The `printings` column holding what a printing with no copy is priced at
    by `source` (`refresh_printing_prices`)."""
    return "price_ck" if source == "ck" else "price_tcg"


def row_price_lookup_sql(source: str) -> str:
    """The price of a row that may have no copy (`ROW_IS_FOIL`), for a WHERE
    clause. With no copy it is on the printing, and `latest_prices` is unread."""
    return (f"CASE WHEN c.id IS NULL THEN p.{printing_price_column(source)}"
            f" ELSE {price_lookup_sql(source, COPY_IS_FOIL)} END")


def enrich_price_joins(is_foil: str) -> List[str]:
    """The price joins alone -- everything a display price can be built from.

    Totals scan the whole result and never render a link, so they take this
    rather than the full set.
    """
    return [
        f"LEFT JOIN latest_prices {alias} ON {_price_row(alias, *key, is_foil)}"
        for alias, *key in (_CK_BUY, _CK_RETAIL, _TCG)
    ]


#: Resolve the double-faced ambiguity to one uuid before joining.  See the
#: module docstring. `printing_id` is not unique in `mtgjson_printings` --
#: MTGJSON emits one row per face of a double-faced card, both carrying the
#: same scryfallId with a different Card Kingdom link each -- so this must
#: resolve to the front face's uuid (mtgjson_faces) rather than pick whichever
#: row a bare LIMIT 1 happens to return first (de-xpu).
CK_URL_JOIN = (
    "LEFT JOIN mtgjson_printings _mp ON _mp.uuid ="
    f" {front_face_uuid_sql('p.printing_id')}"
)


def enrich_joins(is_foil: str) -> List[str]:
    """Prices and the Card Kingdom link, for a query that renders both."""
    return enrich_price_joins(is_foil) + [CK_URL_JOIN]


def enrich_columns(is_foil: str) -> str:
    """`ck_price`, `tcg_price` and `ck_url`, as a SELECT-list fragment.

    A foil copy falls back to the nonfoil URL when there is no foil one; a
    missing row leaves the empty string rather than NULL, because the client
    renders the link unconditionally.
    """
    return ",\n".join([
        f"{CK_PRICE_SQL} AS ck_price",
        f"{TCG_PRICE_SQL} AS tcg_price",
        f"COALESCE(NULLIF(CASE WHEN {is_foil} THEN _mp.ck_url_foil END, ''),"
        " _mp.ck_url, '') AS ck_url",
    ])
