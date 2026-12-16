"""`testenv shots` serves the tree over fixture data that holds a deck and a cube."""

import http.client
import json
import sqlite3
import sys
import tomllib
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import shots_serve  # noqa: E402

from mtg_collector.cli.crack_pack_server import recent_ingest_images  # noqa: E402


def _redirect(url: str) -> str:
    """Where `url` sends its reader, without going there."""
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.netloc)
    conn.request("GET", f"{parts.path}?{parts.query}")
    response = conn.getresponse()
    assert response.status == 302, (url, response.status, response.read())
    return response.getheader("Location")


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


def test_a_review_capture_holds_the_cards_the_mockup_draws_each_waiting_for_the_person(tmp_path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, ["/disambiguate"])
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    photos = recent_ingest_images(conn, None)
    assert [p["cards"][0]["claude_name"] for p in photos] == [
        "Eclipsed Merrow", "Scythe Tiger", "Aether Figment", "Nourish", "Island",
        "Guul Draz Assassin", "Tranquil Path"]
    first = photos[0]["cards"][0]
    assert (first["state"], first["picked_by"], round(first["confidence"], 2)) == (
        "chosen", "recognition", 0.91)
    assert [(c["collector_number"], c["price"]) for c in first["candidates"]] == [
        ("221", "0.18"), ("339", "0.24")]


def test_a_review_capture_serves_each_listed_photo_without_an_image_store(tmp_path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, ["/recent"])
    with shots_serve.serve(tmp_path, db, ["/recent"]) as base:
        with urllib.request.urlopen(base + "/api/ingest2/recent") as listed:
            image_url = json.load(listed)[0]["image_url"]
        to_store = _redirect(base + image_url)
        picture = _redirect(to_store)
    assert "2352750d-404d-4928-9bdb-1b0db599b70f" in picture
