"""`testenv shots` draws `/` with the figures issue #842's mockup shows."""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import shots_serve  # noqa: E402


def test_the_home_capture_holds_the_batches_and_cubes_its_mockup_shows(tmp_path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, ["/"])
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 138
    assert conn.execute("SELECT COUNT(*) FROM cubes").fetchone()[0] == 2
