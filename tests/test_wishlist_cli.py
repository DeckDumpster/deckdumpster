"""``mtg wishlist add`` names cards and printings the way the web and /mcp do."""

from argparse import Namespace

from mtg_collector.cli import wishlist
from mtg_collector.db.connection import get_connection
from mtg_collector.db.models import (
    Card,
    CardRepository,
    Printing,
    PrintingRepository,
    Set,
    SetRepository,
)
from mtg_collector.db.schema import init_db


def _add(db, **given):
    args = Namespace(
        db_path=db, wishlist_action="add", name="Front", set_code=None, cn=None,
        max_price=None, priority=0, notes=None)
    vars(args).update(given)
    wishlist.run(args)


def test_add_finds_a_front_face_and_refuses_a_number_without_a_set(tmp_path, capsys):
    db = str(tmp_path / "c.sqlite")
    conn = get_connection(db)
    init_db(conn)
    CardRepository(conn).upsert(Card(oracle_id="o", name="Front // Back"))
    SetRepository(conn).upsert(Set(set_code="abc", set_name="ABC"))
    PrintingRepository(conn).upsert(Printing(
        printing_id="p", oracle_id="o", set_code="abc", collector_number="7"))
    conn.commit()

    _add(db, cn="7")
    assert "needs set_code" in capsys.readouterr().out
    _add(db, set_code="ABC", cn="7")
    assert "Front // Back (ABC #7)" in capsys.readouterr().out
    assert [r[0] for r in get_connection(db).execute("SELECT printing_id FROM wishlist")] == ["p"]
