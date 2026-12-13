"""`mtg setup --demo` loads the server's own database, which is no tenant's (sp-msmqi3)."""

from argparse import Namespace
from contextlib import closing
from pathlib import Path

import pytest

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.cli import setup_cmd
from mtg_collector.db.connection import open_connection
from mtg_collector.tenancy import images

FIXTURE = Path(__file__).parent / "fixtures" / "test-data.sqlite"


@pytest.fixture
def setup_demo(tmp_path, monkeypatch):
    """Run `mtg setup --demo --from-fixture`; return the queued rows' ids and the file."""
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setattr(images, "put", lambda *args, **kwargs: None)
    db = tmp_path / "collection.sqlite"

    def run():
        setup_cmd.run(Namespace(db_path=str(db), from_fixture=str(FIXTURE), demo=True, wipe=False))
        with closing(open_connection(str(db), wal=False)) as conn:
            rows = conn.execute("SELECT id, status FROM ingest_images ORDER BY id").fetchall()
        return [r["id"] for r in rows if r["status"] == "READY_FOR_OCR"], db

    return run


@pytest.fixture
def recognised(monkeypatch):
    calls = []
    monkeypatch.setattr(cps, "_process_image_background", lambda *args: calls.append(args))
    return calls


def test_multi_tenant_setup_leaves_demo_photos_queued_for_their_tenant(
        setup_demo, monkeypatch):
    monkeypatch.setenv("MTGC_MULTITENANT", "1")

    queued, _ = setup_demo()

    assert queued


def test_single_tenant_setup_recognises_the_demo_photos(setup_demo, recognised, monkeypatch):
    monkeypatch.delenv("MTGC_MULTITENANT", raising=False)

    queued, db = setup_demo()

    assert queued
    assert recognised == [(str(db), image_id) for image_id in queued]
