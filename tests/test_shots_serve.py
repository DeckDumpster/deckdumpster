"""`testenv shots` serves the tree over fixture data that holds a deck and a cube."""

import sqlite3
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import shots_serve  # noqa: E402

from mtg_collector.db.growth import UNFILTERED_WHERE, compute_series  # noqa: E402
from mtg_collector.db.models import BatchRepository, OrderRepository, SealedCollectionRepository  # noqa: E402
from mtg_collector.db.set_index import set_index  # noqa: E402
from mtg_collector.services.value import collection_summary  # noqa: E402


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


def test_a_capture_of_the_home_page_holds_the_figures_its_mockup_shows(tmp_path):
    db = tmp_path / "home.sqlite"
    shots_serve.build_db(db, ["/"])
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row

    assert collection_summary(conn) == {
        "owned_copies": 10684, "reserved_copies": 3238, "available_copies": 7446,
        "decks": 89, "deck_groups": 0, "total_value": 6802.95}
    history = compute_series(conn, where_sql=UNFILTERED_WHERE, params=[], range_days=30)
    assert round(6802.95 - history["tcg_values"][0], 2) == 392.24
    assert history["tcg_values"][-1] == 6802.95
    sets = set_index(conn)
    assert len(sets) == 1036
    assert sum(s["owned_all"] > 0 for s in sets) == 145
    assert sum(s["total_all"] > 0 and s["owned_all"] == s["total_all"] for s in sets) == 2
    sealed = SealedCollectionRepository(conn).stats()
    assert (sealed["total_quantity"], round(sealed["market_value"], 2)) == (157, 12179.06)
    orders = OrderRepository(conn).list_all()
    awaiting = [o["ordered_count"] for o in orders if o["ordered_count"]]
    assert (len(orders), len(awaiting), sum(awaiting)) == (70, 7, 20)
    batches = BatchRepository(conn).list_all()
    assert len(batches) == 138
    assert batches[0]["name"] == "Final Fantasy: Through the Ages binder"
    assert conn.execute("SELECT COUNT(*) FROM ingest_images WHERE status = 'PROCESSING'").fetchone()[0] == 2
