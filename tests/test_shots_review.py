"""The Review page's capture holds the cards its mockup draws, photos included."""

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import shots_serve  # noqa: E402

from mtg_collector.cli.crack_pack_server import recent_ingest_images  # noqa: E402

STORE_ENV = ("AWS_ENDPOINT_URL", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
             "AWS_DEFAULT_REGION", "MTGC_LAKE_S3_BUCKET")

# The browser's part: follow a listed photo to the store, and the store to its picture.
FOLLOW_A_PHOTO = """
import fs from 'fs';
const base = process.env.SHOTS_BASE_URL;
const photos = await (await fetch(base + '/api/ingest2/recent')).json();
const toStore = await fetch(base + photos[0].image_url, {redirect: 'manual'});
const toPicture = await fetch(toStore.headers.get('location'), {redirect: 'manual'});
fs.writeFileSync(process.env.FOLLOWED, toPicture.headers.get('location'));
"""


def _isolate_store_env(monkeypatch):
    """The fill writes these; have them put back afterwards."""
    for var in STORE_ENV:
        monkeypatch.setenv(var, "")


def test_a_review_capture_holds_the_cards_the_mockup_draws_each_waiting_for_the_person(
        tmp_path, monkeypatch):
    _isolate_store_env(monkeypatch)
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


def test_a_review_capture_serves_each_listed_photo_without_an_image_store(tmp_path, monkeypatch):
    _isolate_store_env(monkeypatch)
    script = tmp_path / "follow.mjs"
    script.write_text(FOLLOW_A_PHOTO)
    monkeypatch.setenv("SHOTS_PAGES", "review=/recent")
    monkeypatch.setenv("SHOTS_CAPTURE", str(script))
    monkeypatch.setenv("FOLLOWED", str(tmp_path / "followed"))
    assert shots_serve.main() == 0
    assert "2352750d-404d-4928-9bdb-1b0db599b70f" in (tmp_path / "followed").read_text()
