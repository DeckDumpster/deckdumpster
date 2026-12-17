"""The deck group page's captures have a group to draw."""

import sqlite3
import sys
from pathlib import Path

from mtg_collector.db.models import DeckGroupRepository

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import shots_serve  # noqa: E402


def test_the_group_address_has_a_group_of_decks(tmp_path):
    db = tmp_path / "collection.sqlite"
    shots_serve.build_db(db, ["/deck-groups/1"])
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    repo = DeckGroupRepository(conn)
    group = repo.get(1)
    conn.close()
    assert (group["deck_count"], group["card_count"]) == (8, 160) and group["total_value"] > 0
