"""`testenv shots` draws `/binders/1` with the binder issue #852's images show."""

import sqlite3
import sys
from pathlib import Path

from mtg_collector.db.models import BinderRepository

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import shots_serve  # noqa: E402


def test_a_capture_of_the_binder_page_holds_the_mockups_binder(tmp_path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, ["/binders/1"])
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    repo = BinderRepository(conn)
    binder = repo.get(1)
    assert (binder["name"], binder["card_count"], round(binder["total_value"], 2)) == (
        "Innistrad rares", 67, 107.39)
    positions = [(c["page"], c["slot"]) for c in repo.get_cards(1)]
    assert positions.count((None, None)) == 4 and max(p for p, _ in positions if p) == 7
