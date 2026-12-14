"""A deck's or binder's Last changed (`updated_at`) moves with the copies it holds.

Every container starts stamped 'then'; `moved` names the ones a call re-stamped.
"""

import sqlite3

import pytest

from mtg_collector.db.models import (
    DECK_STATE_CONSTRUCTED,
    Binder,
    BinderRepository,
    BoxRepository,
    Card,
    CardRepository,
    CollectionEntry,
    CollectionRepository,
    Deck,
    DeckRepository,
    Printing,
    PrintingRepository,
    Set,
    SetRepository,
)
from mtg_collector.db.schema import init_db
from mtg_collector.services.deck_builder import DeckBuilderService


class World:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        init_db(self.conn)
        SetRepository(self.conn).upsert(Set(set_code="test", set_name="Test Set"))
        CardRepository(self.conn).upsert(Card(oracle_id="bolt", name="Lightning Bolt"))
        printings = PrintingRepository(self.conn)
        printings.upsert(Printing(printing_id="plain", oracle_id="bolt",
                                  set_code="test", collector_number="1"))
        printings.upsert(Printing(printing_id="fancy", oracle_id="bolt",
                                  set_code="test", collector_number="2",
                                  border_color="borderless"))
        self.copies = CollectionRepository(self.conn)
        self.decks = DeckRepository(self.conn)
        self.binders = BinderRepository(self.conn)

    def copy(self, printing="plain"):
        return self.copies.add(CollectionEntry(id=None, printing_id=printing, finish="nonfoil"))

    def deck(self, name, holding=(), constructed=False):
        deck_id = self.decks.add(Deck(id=None, name=name))
        self.decks.add_cards(deck_id, list(holding))
        if constructed:
            self.decks.update(deck_id, {"state_id": DECK_STATE_CONSTRUCTED})
        return deck_id

    def binder(self, name, holding=()):
        binder_id = self.binders.add(Binder(id=None, name=name))
        self.binders.add_cards(binder_id, list(holding))
        return binder_id

    def age(self):
        """Stamp every container 'then', so a later call's stamps stand out."""
        self.conn.execute("UPDATE decks SET updated_at = 'then'")
        self.conn.execute("UPDATE binders SET updated_at = 'then'")

    def moved(self):
        """Names of the re-stamped containers; they must all share one stamp."""
        rows = self.conn.execute(
            "SELECT name, updated_at FROM decks WHERE updated_at != 'then' "
            "UNION ALL SELECT name, updated_at FROM binders WHERE updated_at != 'then'"
        ).fetchall()
        assert len({r["updated_at"] for r in rows}) <= 1
        return {r["name"] for r in rows}


@pytest.fixture
def w():
    world = World()
    yield world
    world.conn.close()


def test_adding_cards_to_a_deck_moves_it(w):
    deck = w.deck("target")
    w.deck("bystander")
    copy = w.copy()
    w.age()
    w.decks.add_cards(deck, [copy])
    assert w.moved() == {"target"}


def test_removing_cards_from_a_deck_moves_it(w):
    copy = w.copy()
    deck = w.deck("source", [copy])
    w.deck("bystander")
    w.age()
    w.decks.remove_cards(deck, [copy])
    assert w.moved() == {"source"}


def test_removing_a_copy_the_deck_does_not_hold_moves_nothing(w):
    deck = w.deck("source")
    copy = w.copy()
    w.age()
    w.decks.remove_cards(deck, [copy])
    assert w.moved() == set()


def test_moving_cards_to_a_deck_moves_the_target_and_every_source(w):
    decked, bindered = w.copy(), w.copy()
    w.deck("old deck", [decked])
    w.binder("old binder", [bindered])
    target = w.deck("target")
    w.deck("bystander")
    w.binder("bystander binder")
    w.age()
    w.decks.move_cards([decked, bindered], target)
    assert w.moved() == {"target", "old deck", "old binder"}


@pytest.mark.parametrize("delta", [-1, 1])
def test_adjusting_a_constructed_decks_quantity_moves_it(w, delta):
    held = w.copy()
    w.copy()  # a free copy for +1 to take
    deck = w.deck("built", [held], constructed=True)
    w.deck("bystander")
    w.age()
    w.decks.adjust_card_quantity(deck, "plain", "mainboard", delta)
    assert w.moved() == {"built"}


def test_releasing_a_planned_decks_copies_moves_it(w):
    deck = w.deck("planned", [w.copy()])
    w.age()
    w.decks.release(deck)
    assert w.moved() == {"planned"}


@pytest.mark.parametrize("dry_run, expected", [(False, {"built"}), (True, set())])
def test_a_bling_upgrade_moves_the_deck_only_when_applied(w, dry_run, expected):
    deck = w.deck("built", [w.copy()], constructed=True)
    w.copy("fancy")
    w.age()
    result = DeckBuilderService(w.conn).bling_upgrade(deck, dry_run=dry_run)
    assert result["swaps"]
    assert w.moved() == expected


def test_swapping_in_a_binder_copy_moves_the_binder_and_the_deck(w):
    out, incoming = w.copy(), w.copy()
    deck = w.deck("built", [out], constructed=True)
    w.binder("source binder", [incoming])
    w.binder("bystander")
    w.age()
    w.decks.swap_copy(deck, out, incoming)
    assert w.moved() == {"built", "source binder"}


def test_adding_cards_to_a_binder_moves_it(w):
    binder = w.binder("target")
    w.binder("bystander")
    copy = w.copy()
    w.age()
    w.binders.add_cards(binder, [copy])
    assert w.moved() == {"target"}


def test_removing_cards_from_a_binder_moves_it(w):
    copy = w.copy()
    binder = w.binder("source", [copy])
    w.binder("bystander")
    w.age()
    w.binders.remove_cards(binder, [copy])
    assert w.moved() == {"source"}


def test_a_refused_removal_moves_nothing(w):
    binder = w.binder("source")
    loose = w.copy()
    w.age()
    with pytest.raises(ValueError):
        w.binders.remove_cards(binder, [loose])
    assert w.moved() == set()


def test_moving_cards_to_a_binder_moves_the_target_and_every_source(w):
    bindered, decked = w.copy(), w.copy()
    w.binder("old binder", [bindered])
    w.deck("old deck", [decked])
    target = w.binder("target")
    w.binder("bystander")
    w.age()
    w.binders.move_cards([bindered, decked], target)
    assert w.moved() == {"target", "old binder", "old deck"}


def test_moving_cards_to_a_box_moves_what_they_left(w):
    bindered, decked = w.copy(), w.copy()
    w.binder("old binder", [bindered])
    w.deck("old deck", [decked])
    w.binder("bystander")
    boxes = BoxRepository(w.conn)
    box = w.conn.execute(
        "INSERT INTO boxes (name, created_at, updated_at) VALUES ('box', 'then', 'then')"
    ).lastrowid
    w.age()
    boxes.move_cards([bindered, decked], box)
    assert w.moved() == {"old binder", "old deck"}


@pytest.mark.parametrize("delete", [
    lambda copies, ids: [copies.delete_with_lineage(i) for i in ids],
    lambda copies, ids: copies.delete_all_with_lineage(ids),
    lambda copies, ids: copies.bulk_delete(ids),
], ids=["delete_with_lineage", "delete_all_with_lineage", "bulk_delete"])
def test_deleting_a_binders_copy_moves_the_binder(w, delete):
    copy = w.copy()
    w.binder("source", [copy])
    w.binder("bystander")
    w.age()
    delete(w.copies, [copy])
    assert w.moved() == {"source"}
