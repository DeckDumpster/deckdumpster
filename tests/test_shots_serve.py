"""`testenv shots` serves the tree over fixture data, filled by the page file that claims the path."""

import sqlite3
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import shots_serve  # noqa: E402


def page_file(directory: Path, name: str, *paths: str) -> None:
    (directory / name).write_text(f"PATHS = {paths!r}\n\n\ndef fill(conn):\n    return {name!r}\n")


def test_the_shots_table_runs_the_serve_script_at_both_widths():
    shots = tomllib.loads((ROOT / ".spira" / "testenv.toml").read_text())["shots"]
    assert shots["widths"] == [390, 1280]
    assert shots["argv"][-1] == "scripts/shots_serve.py" and (ROOT / shots["argv"][-1]).is_file()


def test_each_path_a_page_file_states_is_filled_by_that_file(tmp_path):
    page_file(tmp_path, "shots_one.py", "/one", "/one/2")
    page_file(tmp_path, "shots_two.py", "/two")
    page_file(tmp_path, "shots_serve.py", "/never")  # the server is not a page
    fills = shots_serve.page_fills(tmp_path)
    assert {path: fill(None) for path, fill in fills.items()} == {
        "/one": "shots_one.py", "/one/2": "shots_one.py", "/two": "shots_two.py"}


def test_two_page_files_claiming_one_path_is_an_error_naming_both(tmp_path):
    page_file(tmp_path, "shots_one.py", "/same")
    page_file(tmp_path, "shots_two.py", "/same")
    with pytest.raises(SystemExit) as refused:
        shots_serve.page_fills(tmp_path)
    assert all(word in str(refused.value) for word in ("/same", "shots_one.py", "shots_two.py"))


def test_a_path_no_page_file_claims_is_served_the_deck_and_the_cube(tmp_path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, ["/decks"])
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM deck_cards WHERE deck_id = 1").fetchone()[0] > 0
    assert conn.execute("SELECT COUNT(*) FROM cube_lines WHERE cube_id = 1").fetchone()[0] > 0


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
