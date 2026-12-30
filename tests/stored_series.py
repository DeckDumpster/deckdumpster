"""Store a collection's value history for a test, with the lake's own writer.

Only the lake writes `collection_value_history`, and a test stack runs no lake:
this hands `valuation.store` the series computed from the tenant's own file.
"""

import sqlite3

from mtg_collector.db import growth
from mtg_collector.lake import valuation


def write_series(conn: sqlite3.Connection) -> int:
    result = growth.series_rows(conn, where_sql=growth.UNFILTERED_WHERE, params=[])
    return valuation.store(conn, result, growth.collection_rev(conn))


def container_script(db: str = "/data/collection.sqlite", shared: str = "/data/shared.sqlite") -> str:
    """The same, as a `python3 -c` script for an instance's container."""
    return (
        "from mtg_collector.db import growth\n"
        "from mtg_collector.db.connection import open_connection\n"
        "from mtg_collector.lake import valuation\n"
        f"c = open_connection({db!r}, {shared!r})\n"
        "r = growth.series_rows(c, where_sql=growth.UNFILTERED_WHERE, params=[])\n"
        "valuation.store(c, r, growth.collection_rev(c))\n"
    )
