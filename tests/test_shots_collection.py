"""A capture of `/collection` is served over the collection the issue's images show."""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import shots_serve  # noqa: E402


def test_a_capture_of_collection_holds_the_count_and_value_its_images_show(tmp_path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, ["/collection"])
    conn = sqlite3.connect(db)
    count, value = conn.execute(
        "SELECT COUNT(*), ROUND(SUM(lp.price), 2) FROM collection c"
        " JOIN printings p USING (printing_id)"
        " LEFT JOIN latest_prices lp ON lp.set_code = p.set_code"
        " AND lp.collector_number = p.collector_number AND lp.source = 'tcgplayer'"
        " AND lp.price_type = CASE c.finish WHEN 'nonfoil' THEN 'normal' ELSE 'foil' END").fetchone()
    assert (count, value) == (10704, 6767.65)


@pytest.mark.parametrize("pages", [["/collection"], ["/decks"]], ids=["own-data", "seed"])
def test_the_capture_database_is_in_wal_mode_as_a_served_database_is(tmp_path, pages):
    """In any other mode the page's first two requests race to switch it, one is refused
    as locked, and the capture is of a page still loading."""
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, pages)
    assert sqlite3.connect(db).execute("PRAGMA journal_mode").fetchone()[0] == "wal"
