"""Asking about every printing of a card looks its copies up by printing.

With no ANALYZE, SQLite prefers the index on a copy's status, and a subquery run per
printing then rescans every owned copy each time: 2.1 s for the printings of Forest
against 10,500 copies.

To run: uv run pytest tests/test_printings_scan.py -v
"""

import pytest

from mtg_collector.db.models import DeckRepository
from mtg_collector.routes import catalog
from tests.test_card_entry_pages import db  # noqa: F401 -- a fixture
from tests.test_collection_sort_plan import _RecordingConnection


def _printings_route(conn):
    printings = catalog.printings_by_oracle(lambda: conn, "bolt").obj
    return {p["printing_id"]: p["owned_count"] for p in printings}


def _usual_printing(conn):
    return DeckRepository(conn)._usual_printing("bolt")


@pytest.mark.parametrize("ask,answer", [
    (_printings_route, {"bolt-isd": 0, "bolt-m10": 2}),
    (_usual_printing, "bolt-m10"),
])
def test_copies_are_found_by_printing_not_by_rescanning_every_owned_copy(db, ask, answer):  # noqa: F811
    conn = _RecordingConnection(db)
    assert ask(conn) == answer

    (sql, params), = conn.statements
    plan = [r[3] for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params)]
    conn.really_close()
    copies = [step for step in plan if "idx_collection" in step or "SCAN c" in step]
    assert len(copies) == 1 and "idx_collection_printing (printing_id=?)" in copies[0], plan
