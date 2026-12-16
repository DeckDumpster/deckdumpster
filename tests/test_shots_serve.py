"""`testenv shots` serves the tree over fixture data that holds a deck and a cube."""

import sqlite3
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import shots_serve  # noqa: E402

from mtg_collector.db.models import OrderRepository  # noqa: E402


def test_the_shots_table_runs_the_serve_script_at_both_widths():
    shots = tomllib.loads((ROOT / ".spira" / "testenv.toml").read_text())["shots"]
    assert shots["widths"] == [390, 1280]
    assert shots["argv"][-1] == "scripts/shots_serve.py" and (ROOT / shots["argv"][-1]).is_file()


def test_the_capture_database_holds_a_deck_and_a_cube_with_cards(tmp_path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db)
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM deck_cards WHERE deck_id = 1").fetchone()[0] > 0
    assert conn.execute("SELECT COUNT(*) FROM cube_lines WHERE cube_id = 1").fetchone()[0] > 0


def test_the_order_capture_holds_the_order_the_issues_images_show(tmp_path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, ["/orders/118"])
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    repo = OrderRepository(conn)
    assert (repo.get(118).seller_name, repo.get(118).total) == ("JohnsMagicCards", 4.86)
    assert [(c["name"], c["status"], c["purchase_price"], c["tcg_price"], c["ck_price"])
            for c in repo.get_order_cards(118)] == [
        ("Falkenrath Marauders", "ordered", 0.27, 0.23, 0.03),
        ("Laboratory Maniac", "ordered", 2.13, 1.95, 1.15),
        ("Mentor of the Meek", "ordered", 0.29, 0.29, 0.07),
        ("Tribute to Hunger", "ordered", 0.21, 0.13, 0.01)]


def test_a_deck_page_capture_is_served_the_mockups_deck(tmp_path):
    db = tmp_path / "d.sqlite"
    shots_serve.build_db(db, ["/decks/1", "/decks/1?tab=stats"])
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT name, is_precon FROM decks WHERE id = 1").fetchone() == ("Hosts of Mordor", 1)
    assert conn.execute("SELECT COUNT(*) FROM deck_cards WHERE deck_id = 1").fetchone()[0] == 100
