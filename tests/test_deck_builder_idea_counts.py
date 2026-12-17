"""An idea deck's audit and mana analysis count the cards added to it (sp-7af91j.1)."""

import json
import sqlite3
import threading
from contextlib import closing
from functools import partial
from http.client import HTTPConnection

import pytest

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db.models import (
    DECK_STATE_CONSTRUCTED,
    CollectionEntry,
    CollectionRepository,
    DeckRepository,
)
from mtg_collector.services.deck_builder import DeckBuilderService
from tests.legacy_handler import BoundCrackPackHandler

COMMANDER = "Greta, Sweettooth Scourge"  # black-green, cmc 3
ELVES = "Llanowar Elves"  # {G}, cmc 1
COOKIE = "Tough Cookie"  # {1}{G}, cmc 2
PIE = "Bake into a Pie"  # {2}{B}{B}, cmc 4
CULTIVATOR = "Corpseberry Cultivator"  # {1}{B/G}{B/G}, cmc 3


@pytest.fixture
def conn(fixture_copy):
    with closing(sqlite3.connect(fixture_copy)) as conn:
        conn.row_factory = sqlite3.Row
        yield conn


def oracle_id(conn, name):
    return conn.execute("SELECT oracle_id FROM cards WHERE name = ?", (name,)).fetchone()[0]


def printing(conn, name):
    return conn.execute(
        "SELECT p.printing_id FROM printings p JOIN cards c USING (oracle_id)"
        " WHERE c.name = ? AND p.finishes LIKE '%\"nonfoil\"%' ORDER BY p.printing_id LIMIT 1",
        (name,),
    ).fetchone()[0]


def own(conn, name, qty=1):
    """``qty`` new owned nonfoil copies of one printing; returns their ids."""
    repo = CollectionRepository(conn)
    printing_id = printing(conn, name)
    ids = [repo.add(CollectionEntry(id=None, printing_id=printing_id, finish="nonfoil"))
           for _ in range(qty)]
    conn.commit()
    return ids


def idea_deck(conn):
    return DeckBuilderService(conn).create_deck(oracle_id(conn, COMMANDER))["deck_id"]


def plan_quantity(conn, deck_id, name):
    return sum(line["quantity"] for line in DeckRepository(conn).get_expected_cards(deck_id)
               if line["name"] == name)


def test_adding_a_card_moves_the_audit_and_the_mana_analysis(conn):
    svc = DeckBuilderService(conn)
    deck_id = idea_deck(conn)
    [elves] = own(conn, ELVES)

    added = svc.add_card(deck_id, elves, ["Ramp"])

    assert added["deck_card_count"] == 1
    audit = svc.audit(deck_id)
    assert (audit["card_count"], audit["nonland_count"], audit["curve"]) == (1, 1, {1: 1})
    assert audit["template"]["Ramp"]["have"] == 1
    mana = svc.mana_analysis(deck_id)
    assert mana["spell_count"] == 1
    assert mana["pip_counts"]["G"]["count"] == 1
    assert mana["total_colored_pips"] == 1


def test_added_basics_count_as_lands(conn):
    svc = DeckBuilderService(conn)
    deck_id = idea_deck(conn)
    own(conn, "Forest", 3)

    assert svc.add_basics(deck_id, {"Forest": 3})["total_added"] == 3

    mana = svc.mana_analysis(deck_id)
    assert (mana["land_count"], mana["lands_to_add"]) == (3, 35)
    assert plan_quantity(conn, deck_id, "Forest") == 3
    assert svc.audit(deck_id)["template"]["Lands"]["have"] == 3


def test_the_basics_split_does_not_move_when_it_is_applied(conn):
    """Only nonbasic lands leave less of the 38 to basics."""
    svc = DeckBuilderService(conn)
    deck_id = idea_deck(conn)
    repo = DeckRepository(conn)
    elves = {"printing_id": printing(conn, ELVES), "zone": "mainboard", "quantity": 1}
    repo.set_expected_cards(deck_id, [elves])
    split = svc.mana_analysis(deck_id)["basics_split"]
    assert split["Forest"]["count"] == 38

    repo.set_expected_cards(
        deck_id, [elves, {"printing_id": printing(conn, "Forest"), "zone": "mainboard", "quantity": 38}])

    assert svc.mana_analysis(deck_id)["basics_split"] == split


def test_each_planned_copy_counts_once(conn):
    svc = DeckBuilderService(conn)
    deck_id = idea_deck(conn)
    DeckRepository(conn).set_expected_cards(
        deck_id, [{"printing_id": printing(conn, ELVES), "zone": "mainboard", "quantity": 3}])
    conn.commit()

    audit = svc.audit(deck_id)
    assert (audit["card_count"], audit["nonland_count"], audit["curve"]) == (3, 3, {1: 3})
    mana = svc.mana_analysis(deck_id)
    assert (mana["spell_count"], mana["curve"]) == (3, {1: 3})
    assert mana["pip_counts"]["G"]["count"] == 3
    assert mana["generic_total"] == 0


def test_generic_and_hybrid_costs_count_each_planned_copy(conn):
    deck_id = idea_deck(conn)
    DeckRepository(conn).set_expected_cards(
        deck_id,
        [{"printing_id": printing(conn, CULTIVATOR), "zone": "mainboard", "quantity": 3}])
    conn.commit()

    mana = DeckBuilderService(conn).mana_analysis(deck_id)

    assert mana["generic_total"] == 3
    assert {c: p["count"] for c, p in mana["pip_counts"].items()} == {"B": 6, "G": 6}


def test_a_planned_card_is_not_doubled_when_its_copy_is_added(conn):
    svc = DeckBuilderService(conn)
    deck_id = idea_deck(conn)
    DeckRepository(conn).set_expected_cards(
        deck_id, [{"printing_id": printing(conn, ELVES), "zone": "mainboard", "quantity": 1}])
    conn.commit()
    # A copy of another printing: the plan is matched by card, not printing.
    other = conn.execute(
        "SELECT printing_id FROM printings WHERE oracle_id = ? AND printing_id != ?"
        " ORDER BY printing_id LIMIT 1",
        (oracle_id(conn, ELVES), printing(conn, ELVES)),
    ).fetchone()[0]
    elves = CollectionRepository(conn).add(
        CollectionEntry(id=None, printing_id=other, finish="nonfoil"))
    conn.commit()

    svc.add_card(deck_id, elves, ["Ramp"])

    assert plan_quantity(conn, deck_id, ELVES) == 1
    assert svc.audit(deck_id)["card_count"] == 1


def test_an_add_brings_the_plan_up_to_every_copy_already_held(conn):
    svc = DeckBuilderService(conn)
    deck_id = idea_deck(conn)
    # Held but unplanned, as decks filled before adds reached the plan are.
    DeckRepository(conn).add_cards(deck_id, own(conn, "Forest", 2))
    conn.commit()
    own(conn, "Forest")

    svc.add_basics(deck_id, {"Forest": 1})

    assert plan_quantity(conn, deck_id, "Forest") == 3


@pytest.fixture
def server(fixture_copy, tmp_path):
    handler = partial(BoundCrackPackHandler, None, tmp_path, str(fixture_copy))
    httpd = cps.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def request(server, method, path, body=None):
    client = HTTPConnection(*server.server_address, timeout=10)
    try:
        client.request(method, path, body=json.dumps(body) if body else None,
                       headers={"Content-Type": "application/json"})
        response = client.getresponse()
        assert response.status == 200
        return json.loads(response.read())
    finally:
        client.close()


def test_the_http_add_without_categories_is_counted(conn, server):
    deck_id = idea_deck(conn)
    [elves] = own(conn, ELVES)

    added = request(server, "POST", f"/api/deck-builder/{deck_id}/cards",
                    {"collection_id": elves})

    assert added == {"ok": True, "added": 1}
    mana = request(server, "GET", f"/api/deck-builder/{deck_id}/mana-analysis")
    assert mana["spell_count"] == 1


def test_a_constructed_deck_gives_the_figures_it_gave_before(conn):
    """The expected figures are origin/main's for the same deck."""
    svc = DeckBuilderService(conn)
    deck_id = idea_deck(conn)
    DeckRepository(conn).update(deck_id, {"state_id": DECK_STATE_CONSTRUCTED})
    conn.commit()
    svc.add_card(deck_id, own(conn, ELVES)[0], ["Ramp"])
    svc.add_card(deck_id, own(conn, COOKIE)[0])
    [pie] = own(conn, PIE)
    svc.add_card(deck_id, pie)
    own(conn, "Forest", 3)
    svc.add_basics(deck_id, {"Forest": 3})
    # The row a deleted collection entry leaves behind.
    conn.execute("UPDATE deck_cards SET collection_id = NULL WHERE collection_id = ?", (pie,))
    conn.commit()

    audit = svc.audit(deck_id)
    assert (audit["card_count"], audit["nonland_count"]) == (6, 3)
    assert audit["curve"] == {1: 1, 2: 1, 4: 1}
    assert {role: cat["have"] for role, cat in audit["template"].items() if cat["have"]} == {
        "Lands": 3, "Ramp": 1}
    mana = svc.mana_analysis(deck_id)
    assert (mana["spell_count"], mana["land_count"], mana["lands_to_add"]) == (3, 3, 35)
    assert mana["curve"] == {1: 1, 2: 1, 4: 1}
    assert {c: p["count"] for c, p in mana["pip_counts"].items()} == {"B": 2, "G": 2}
    assert (mana["total_colored_pips"], mana["generic_total"]) == (4, 3)
    # The adds planned nothing: the list still names only the commander.
    assert [(e["name"], e["zone"]) for e in DeckRepository(conn).get_expected_cards(deck_id)] == [
        (COMMANDER, "commander")]


def order(conn, name, qty=1):
    """``qty`` new ordered nonfoil copies of one printing; returns their ids."""
    repo = CollectionRepository(conn)
    printing_id = printing(conn, name)
    ids = [repo.add(CollectionEntry(id=None, printing_id=printing_id, finish="nonfoil",
                                    status="ordered"))
           for _ in range(qty)]
    conn.commit()
    return ids


def planned_deck(conn, *lines):
    """An idea deck whose plan is ``lines`` of (card name, zone, quantity)."""
    deck_id = idea_deck(conn)
    DeckRepository(conn).set_expected_cards(
        deck_id, [{"printing_id": printing(conn, name), "zone": zone, "quantity": qty}
                  for name, zone, qty in lines])
    conn.commit()
    return deck_id


def plan_counts(server, deck_id, name):
    """The counts of each of a card's lines in the deck's plan, by zone."""
    plan = request(server, "GET", f"/api/deck-builder/{deck_id}")["plan"]
    return {line["zone"]: line["counts"] for line in plan["lines"] if line["name"] == name}


def test_a_line_says_how_much_of_what_it_lacks_is_on_order(conn, server):
    deck_id = planned_deck(conn, (ELVES, "mainboard", 4))
    DeckRepository(conn).add_cards(deck_id, own(conn, ELVES) + order(conn, ELVES))
    conn.commit()
    order(conn, ELVES)
    own(conn, ELVES)

    assert plan_counts(server, deck_id, ELVES) == {
        "mainboard": {"held": 1, "short": 3, "to_buy": 0, "ordered": 2}}


def test_a_copy_on_order_for_another_deck_is_not_on_order_for_this_one(conn, server):
    other = idea_deck(conn)
    DeckRepository(conn).add_cards(other, order(conn, ELVES))
    conn.commit()
    deck_id = planned_deck(conn, (ELVES, "mainboard", 1))

    counts = plan_counts(server, deck_id, ELVES)["mainboard"]

    assert (counts["ordered"], counts["to_buy"]) == (0, 1)


def test_a_copy_on_order_fills_only_one_of_a_cards_two_lines(conn, server):
    deck_id = planned_deck(conn, (ELVES, "mainboard", 1), (ELVES, "sideboard", 1))
    order(conn, ELVES)

    counts = plan_counts(server, deck_id, ELVES)

    assert sorted(counts) == ["mainboard", "sideboard"]
    assert sum(c["ordered"] for c in counts.values()) == 1
    assert sum(c["to_buy"] for c in counts.values()) == 1


def test_a_plan_with_nothing_on_order_counts_none_and_keeps_its_figures(conn, server):
    deck_id = planned_deck(conn, (ELVES, "mainboard", 2), (COOKIE, "mainboard", 1),
                           (PIE, "sideboard", 1))
    DeckRepository(conn).add_cards(deck_id, own(conn, ELVES))
    conn.commit()
    own(conn, COOKIE)

    plan = request(server, "GET", f"/api/deck-builder/{deck_id}")["plan"]

    assert {line["name"]: line["counts"] for line in plan["lines"]} == {
        ELVES: {"held": 1, "short": 1, "to_buy": 1, "ordered": 0},
        COOKIE: {"held": 0, "short": 1, "to_buy": 0, "ordered": 0},
        PIE: {"held": 0, "short": 1, "to_buy": 1, "ordered": 0}}
