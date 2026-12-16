"""`testenv shots` draws `/orders/118` with the order issue #853's images show."""

import sqlite3
import sys
from pathlib import Path

from mtg_collector.db.models import OrderRepository

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import shots_serve  # noqa: E402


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
