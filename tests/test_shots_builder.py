"""`testenv shots` draws the builder's two paths over the sample issue #846's images show."""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import shots_serve  # noqa: E402


@pytest.mark.parametrize("path", ["/deck-builder", "/deck-builder/1"])
def test_each_builder_path_is_captured_over_the_mockups_deck(tmp_path, path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, [path])
    conn = sqlite3.connect(db)
    name, commander = conn.execute(
        "SELECT d.name, c.name FROM decks d JOIN cards c ON c.oracle_id = d.commander_oracle_id"
        " WHERE d.id = 1").fetchone()
    assert commander == "Olivia Voldaren"
    assert conn.execute("SELECT COUNT(*) FROM deck_expected_cards WHERE deck_id = 1").fetchone()[0] > 30
