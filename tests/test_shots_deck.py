"""`testenv shots` draws `/decks/1` with the deck issue #845's images show."""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import shots_serve  # noqa: E402


def test_a_deck_page_capture_is_served_the_mockups_deck(tmp_path):
    db = tmp_path / "d.sqlite"
    shots_serve.build_db(db, ["/decks/1", "/decks/1?tab=stats"])
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT name, is_precon FROM decks WHERE id = 1").fetchone() == ("Hosts of Mordor", 1)
    assert conn.execute("SELECT COUNT(*) FROM deck_cards WHERE deck_id = 1").fetchone()[0] == 100
