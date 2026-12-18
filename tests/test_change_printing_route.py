"""Changing a copy's printing from the card sheet never answers 500.

The sheet sends PUT /api/collection/<id> with only printing_id, then reloads
the copies of the printing it was opened on.

To run: uv run pytest tests/test_change_printing_route.py -v
"""

from starlette.testclient import TestClient

from mtg_collector.asgi_app import create_app
from mtg_collector.db.connection import open_connection
from mtg_collector.db.models import CollectionEntry, CollectionRepository


def test_every_printing_of_a_card_can_be_picked_and_the_sheet_reloads(fixture_copy, tmp_path):
    conn = open_connection(str(fixture_copy))
    oracle_id, printing_id = conn.execute(
        "SELECT oracle_id, MIN(printing_id) FROM printings GROUP BY oracle_id "
        "HAVING COUNT(*) > 2 LIMIT 1").fetchone()
    others = [r[0] for r in conn.execute(
        "SELECT printing_id FROM printings WHERE oracle_id = ? AND printing_id != ?",
        (oracle_id, printing_id))]
    finish = __import__("json").loads(conn.execute(
        "SELECT finishes FROM printings WHERE printing_id = ?", (printing_id,)).fetchone()[0])[0]
    copies = CollectionRepository(conn)
    copy = copies.add(CollectionEntry(id=None, printing_id=printing_id, finish=finish, source="test"))
    copies.add(CollectionEntry(id=None, printing_id=printing_id, finish=finish, source="test"))
    conn.commit()
    conn.close()

    static = tmp_path / "static"
    static.mkdir()
    client = TestClient(create_app(None, static, str(fixture_copy)), raise_server_exceptions=False)

    for other in others:
        r = client.put(f"/api/collection/{copy}", json={"printing_id": other})
        assert r.status_code in (200, 400), (other, r.status_code, r.text)
        for url in (f"/api/collection/copies?printing_id={printing_id}",
                    f"/api/card/{printing_id}",
                    f"/api/collection/copies?printing_id={other}"):
            assert client.get(url).status_code == 200, (other, url)
        # put it back so each printing is tried from the same start
        assert client.put(f"/api/collection/{copy}",
                          json={"printing_id": printing_id, "finish": finish}).status_code == 200
