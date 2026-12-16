"""`testenv shots` serves the tree over fixture data that holds a deck and a cube."""

import http.client
import sqlite3
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import shots_review  # noqa: E402
import shots_serve  # noqa: E402

from mtg_collector.cli.crack_pack_server import recent_ingest_images  # noqa: E402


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


def test_a_review_capture_serves_each_photo_without_an_image_store(tmp_path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, ["/recent"])
    with shots_review.photo_store(db) as env:
        url = f"{env['AWS_ENDPOINT_URL']}/b/tenant-files/single/ingest/camera_2026-03-05T16-58-42_7.jpg"
        head = http.client.HTTPConnection(urlsplit(url).netloc)
        head.request("HEAD", urlsplit(url).path)
        assert head.getresponse().getheader("ETag")
        get = http.client.HTTPConnection(urlsplit(url).netloc)
        get.request("GET", urlsplit(url).path)
        response = get.getresponse()
        assert response.status == 302
        assert "2352750d-404d-4928-9bdb-1b0db599b70f" in response.getheader("Location")
