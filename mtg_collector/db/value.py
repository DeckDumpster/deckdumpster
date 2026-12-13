"""The market value of a set of copies: one rule for every `total_value`.

A deck, a cube, a binder, a deck group and the whole collection all total the
price Collection's Price column shows -- the `price_sources` setting's first
source, in the finish each copy was recorded in -- over their owned and ordered
copies, which are the statuses that page lists by default. What was paid
(`purchase_price`) is never part of it.
"""

from typing import Optional

from mtg_collector.db.enrich import (
    COPY_IS_FOIL,
    display_price_sql,
    enrich_price_joins,
)


def value_sql(conn, copy_ids: Optional[str] = None) -> str:
    """A scalar subquery: the value of the copies whose ids `copy_ids` selects.

    `copy_ids` is a SELECT of `collection.id`s and may be correlated with the
    query it is embedded in; None means every copy. It binds no parameters.
    """
    return (
        f"(SELECT ROUND(COALESCE(SUM({display_price_sql(conn)}), 0), 2)"
        f" {_FROM} "
        + " ".join(enrich_price_joins(COPY_IS_FOIL))
        + f" {_covered(copy_ids)})"
    )


def count_sql(copy_ids: Optional[str] = None) -> str:
    """A scalar subquery: how many copies `value_sql(conn, copy_ids)` totals."""
    return f"(SELECT COUNT(*) {_FROM} {_covered(copy_ids)})"


_FROM = "FROM collection c JOIN printings p ON p.printing_id = c.printing_id"


def _covered(copy_ids: Optional[str]) -> str:
    where = f"c.id IN ({copy_ids}) AND " if copy_ids else ""
    # `+c.status` keeps the planner off idx_collection_status: with no
    # sqlite_stat1 it takes that index and walks every owned copy once per
    # container instead of seeking the container's own ids.
    return f"WHERE {where}+c.status IN ('owned', 'ordered')"
