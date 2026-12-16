"""`testenv shots` serves the tree over fixture data that holds a deck and a cube."""

import sqlite3
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import shots_serve  # noqa: E402

from mtg_collector.db.models import BinderRepository  # noqa: E402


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


def test_a_capture_of_the_binder_page_holds_the_mockups_binder(tmp_path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, ["/binders/2"])
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    repo = BinderRepository(conn)
    binder = repo.get(2)
    assert (binder["name"], binder["card_count"], round(binder["total_value"], 2)) == (
        "Innistrad rares", 67, 107.39)
    positions = [(c["page"], c["slot"]) for c in repo.get_cards(2)]
    assert positions.count((None, None)) == 4 and max(p for p, _ in positions if p) == 7
