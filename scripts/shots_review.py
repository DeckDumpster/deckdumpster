"""The capture data for the Review page: the seven cards its mockup draws.

`testenv shots` judges the page against images of issue #855's mockup, which lists these
cards under To review, so each is stored as a finished reading whose printing only
recognition picked. A photo is served from the image store, which a capture does not have, so `fill` also
starts a stand-in that answers each photo with the picture of the printing the mockup
stands in for it. It lives as long as the process that serves the capture, and is named in
that process's environment, which the server inherits.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

PATHS = ("/recent", "/process", "/disambiguate")
SAMPLE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "shots-review.json"


def _photos() -> list[dict]:
    return json.loads(SAMPLE.read_text())["photos"]


def fill(conn: sqlite3.Connection) -> None:
    """Add the mockup's photos, under their own ids so the newest is listed first."""
    _serve_photos()
    for photo in _photos():
        card = photo["cards"][0]
        candidates = card["candidates"]
        first = candidates[0]
        reading = {"name": card["name"], "fragment_indices": [0], "notes": card["notes"],
                   "printing_ids": [c["printing_id"] for c in candidates]}
        fragment = {"text": card["ocr_name"], "confidence": card["confidence"],
                    "bbox": {"x": 0, "y": 0, "w": 1, "h": 1}}
        finish = "nonfoil" if "nonfoil" in first["finishes"] else first["finishes"][0]
        stamp = f"2026-03-05T00:00:00.{photo['id']:03d}Z"
        conn.execute(
            "INSERT INTO ingest_images (id, filename, stored_name, md5, status, ocr_result,"
            " claude_result, scryfall_matches, disambiguated, confirmed_finishes, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'DONE', ?, ?, ?, ?, ?, ?, ?)",
            (photo["id"], photo["filename"], photo["filename"], f"shots-review-{photo['id']}",
             json.dumps([fragment]), json.dumps([reading]), json.dumps([candidates]),
             json.dumps([first["printing_id"]]), json.dumps([finish]), stamp, stamp))


def _serve_photos() -> None:
    """Stand in for the image store, and point this process's environment at it."""
    pictures = {}
    for photo in _photos():
        card = photo["cards"][0]
        pictures[photo["filename"]] = next(
            c["image_uri"] for c in card["candidates"] if c["printing_id"] == card["printing_id"])

    class Store(BaseHTTPRequestHandler):
        def _answer(self, status: int) -> None:
            name = unquote(urlsplit(self.path).path.rsplit("/", 1)[-1])
            self.send_response(status if name in pictures else 404)
            if name in pictures:
                self.send_header("ETag", '"shots"')
                if status == 302:
                    self.send_header("Location", pictures[name])
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self):
            self._answer(200)

        def do_GET(self):
            self._answer(302)

        def log_message(self, *args):
            pass

    store = ThreadingHTTPServer(("127.0.0.1", 0), Store)
    threading.Thread(target=store.serve_forever, daemon=True).start()
    os.environ.update({
        "AWS_ENDPOINT_URL": f"http://127.0.0.1:{store.server_address[1]}",
        "AWS_ACCESS_KEY_ID": "shots", "AWS_SECRET_ACCESS_KEY": "shots",
        "AWS_DEFAULT_REGION": "us-east-1", "MTGC_LAKE_S3_BUCKET": "shots"})
