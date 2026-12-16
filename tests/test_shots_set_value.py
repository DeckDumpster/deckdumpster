"""`testenv shots` draws `/set-value` with the sets and figures its mockup shows."""

import sqlite3
import sys
from pathlib import Path

from mtg_collector.db.set_index import set_index
from mtg_collector.db.set_value import set_value_cards

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import shots_serve  # noqa: E402


def test_a_capture_of_the_set_value_page_holds_the_sets_its_mockup_shows(tmp_path):
    db = tmp_path / "set-value.sqlite"
    shots_serve.build_db(db, ["/set-value?s=isd&s=sos"])
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row

    rows = set_value_cards(conn, ["isd", "sos"])
    assert (len(rows), sum(r["price"] is not None for r in rows)) == (632, 630)
    assert round(sum((r["price"] or 0) * r["owned"] for r in rows)) == 420
    assert round(sum(r["price"] or 0 for r in rows if not r["owned"])) == 286
    assert {s["set_code"] for s in set_index(conn)} >= {"isd", "sos"}
